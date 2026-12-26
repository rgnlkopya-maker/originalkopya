"""Cari impact of negotiable instruments. Historical unlinked records never get imported."""
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from core.customer_currency import card_currency
from core.instrument_models import NegotiableInstrument
from core.models import Musteri
from suppliers.models import Supplier
from suppliers.currency import supplier_currency
from core.instrument_cari_corrections import correction_rows, supplier_sequence_at, with_supplier_credit_sequence

CUSTOMER_STATES = ("PORTFOLIO", "BANK", "ENDORSED", "COLLECTED")
SUPPLIER_STATES = Q(status="ENDORSED", given_date__isnull=False) | Q(direction="OUT", status="PAID", paid_date__isnull=False)
INVALID_STATES = ("CANCELLED", "RETURNED", "BOUNCED")

def customer_credits():
    return NegotiableInstrument.objects.filter(credited_to_customer=True,direction="IN",status__in=CUSTOMER_STATES)

def supplier_credits():
    return NegotiableInstrument.objects.filter(supplier__isnull=False).filter(SUPPLIER_STATES)

def validate_new_customer(data):
    customer=data.get("customer")
    if not customer or not customer.aktif:
        raise ValueError("Aktif müşteri seçin.")
    card_currency(customer,data.get("currency"))
    if not data.get("transaction_date") or data["transaction_date"]>timezone.localdate():
        raise ValueError("Alınan evrak için bugün veya geçmişte işlem tarihi girin.")
    if not data.get("document_number","").strip():
        raise ValueError("Mükerrer tahsilatı önlemek için evrak numarası girin.")
    if not data.get("amount") or data["amount"]<=0:
        raise ValueError("Evrak tutarı sıfırdan büyük olmalıdır.")
    if data.get("status") not in CUSTOMER_STATES:
        raise ValueError("Yeni müşteri evrakı geçerli bir portföy durumunda olmalı.")

def validate_supplier(data, old=None):
    supplier=data.get("supplier")
    if not supplier:
        return
    if not supplier.aktif and (not old or old.supplier_id!=supplier.pk):
        raise ValueError("Aktif tedarikçi seçin.")
    supplier_currency(supplier,data.get("currency"))
    if not data.get("amount") or data["amount"]<=0:
        raise ValueError("Evrak tutarı sıfırdan büyük olmalıdır.")
    if data.get("status")=="ENDORSED":
        if not (data.get("document_number") or "").strip():
            raise ValueError("Ciro için evrak numarası girin.")
        day=data.get("given_date")
        if not day or day>timezone.localdate():
            raise ValueError("Geçerli ciro tarihi girin.")
    if data.get("direction")=="IN" and data.get("status")=="ENDORSED" and data.get("transaction_date") and data.get("given_date") and data["given_date"]<data["transaction_date"]:
        raise ValueError("Ciro tarihi evrakın alındığı tarihten önce olamaz.")

def before_create(record):
    if record.direction=="IN" and record.customer_id:
        customer=Musteri.objects.select_for_update().get(pk=record.customer_id)
        card_currency(customer,record.currency)
        if not customer.aktif:
            raise ValueError("Pasif müşteri seçilemez.")
        # Distinct check and note families; no second active receipt with this number.
        kinds=("CHECK","CK_CUST","CK_END") if record.kind in ("CHECK","CK_CUST","CK_END") else ("NOTE","NT_CUST","NT_END")
        if NegotiableInstrument.objects.filter(customer=customer,direction="IN",kind__in=kinds,document_number__iexact=record.document_number.strip()).exclude(status__in=INVALID_STATES).exists():
            raise ValueError("Bu müşterinin aynı numaralı çek/senedi zaten kayıtlı.")
        record.credited_to_customer=True

def link_supplier(record):
    if record.supplier_id:
        supplier=Supplier.objects.select_for_update().get(pk=record.supplier_id)
        supplier_currency(supplier,record.currency)
        if record.direction=="OUT" and record.status in ("ENDORSED","PAID"):
            if not record.document_number.strip():
                raise ValueError("Ödeme için evrak numarası girin.")
            kinds=("CHECK","CK_OWN") if record.kind in ("CHECK","CK_OWN") else ("NOTE","NT_OWN")
            if NegotiableInstrument.objects.filter(supplier=supplier,direction="OUT",kind__in=kinds,
                    document_number__iexact=record.document_number.strip()).filter(SUPPLIER_STATES).exclude(pk=record.pk).exists():
                raise ValueError("Bu tedarikçiye aynı numaralı evrak zaten işlendi.")
        if record.status=="ENDORSED" or record.direction=="OUT":
            record.given_to=supplier.ad

def instrument_rows(party):
    is_supplier=isinstance(party,Supplier)
    records=(NegotiableInstrument.objects.filter(supplier=party) if is_supplier else
             NegotiableInstrument.objects.filter(customer=party,credited_to_customer=True,direction="IN"))
    if is_supplier:
        records = with_supplier_credit_sequence(records)
    records = records.prefetch_related("cari_corrections")
    for record in records:
        if is_supplier:
            if record.status=="ENDORSED":
                day=record.given_date
                effective=bool(day)
            elif record.direction=="OUT" and record.status=="PAID":
                day=record.given_date or record.paid_date
                effective=bool(record.paid_date)
            else:
                day=record.given_date or record.transaction_date
                effective=False
            if not day: continue
        else:
            day=record.transaction_date
            effective=record.status in CUSTOMER_STATES
        if not day:continue
        if not effective and any(
                item.supplier_id == party.pk if is_supplier else item.customer_id == party.pk
                for item in record.cari_corrections.all()):
            continue
        row=dict(date=day,sequence_at=supplier_sequence_at(record) if is_supplier and effective else record.created_at,kind=("Ciro / Evrak ödemesi" if is_supplier else "Çek / Senet tahsilatı"),
                 reference=record.document_number or f"Evrak #{record.pk}",method=record.get_kind_display(),
                 invoice_link=reverse("instrument_detail",kwargs={"pk":record.pk}),due=record.due_date,
                 description=record.get_kind_display()+" · "+record.get_status_display(),status=record.get_status_display(),
                 currency=record.currency,key=(day,record.pk,4))
        if is_supplier: row["paid"]=record.amount if effective else 0
        else: row["amount"]=-record.amount if effective else 0
        yield row

    yield from correction_rows(party, is_supplier=is_supplier)
