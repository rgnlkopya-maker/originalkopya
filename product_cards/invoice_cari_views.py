from decimal import Decimal, ROUND_HALF_UP, InvalidOperation, localcontext
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction, IntegrityError
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST
from app_settings.access import has_full_access
from core.models import Musteri
from core.customer_currency import card_currency
from .invoice_models import InvoiceDraft, StandaloneInvoice, CustomerInvoiceDebit, CustomerInvoiceCariEvent
from .invoice_views import _assign_shared_ft_number, _invoice_release_date


def debit_snapshot(invoice, manual):
    rows = []
    if not manual:
        for line in invoice.lines.select_related("order").order_by("pk"):
            rows.append((f"{line.order.siparis_numarasi} · {line.order.urun_kodu}", Decimal(1), "Adet", line.price, line.vat_rate))
    for line in (invoice.lines if manual else invoice.manual_lines).order_by("pk"):
        rows.append((line.description, line.quantity, getattr(line, "unit", "Adet"), line.unit_price, line.vat_rate))
    if not rows:
        raise ValueError("Boş fatura cariye kaydedilemez.")
    items = []
    with localcontext() as ctx:
        ctx.prec = 40
        total = Decimal(0)
        for description, qty, unit, price, vat in rows:
            if not all(x.is_finite() for x in (qty, price, vat)) or qty <= 0 or price < 0 or not 0 <= vat <= 100:
                raise ValueError("Fatura kalemlerinin tutarlarını kontrol edin.")
            total += qty * price * (1 + vat / Decimal(100))
            items.append({"description": description, "quantity": str(qty), "unit": unit, "unit_price": str(price), "vat": str(vat)})
        total = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not 0 < total < Decimal("1e24"):
        raise ValueError("Fatura toplamı geçersiz.")
    return total, items


def _apply(request, invoice_id, manual=False):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    dest = redirect("invoice_list") if request.POST.get("from_list") == "1" else redirect("standalone_invoice_edit" if manual else "invoice_detail", invoice_id=invoice_id)
    action = request.POST.get("action")
    if action not in ("post", "unpost") or request.POST.get("confirm") != "1":
        messages.error(request, "Cari işlem onayı gerekli.", extra_tags="invoice_notice")
        return dest
    try:
        with transaction.atomic():
            model = StandaloneInvoice if manual else InvoiceDraft
            qs = model.objects.select_for_update()
            if manual: qs = qs.filter(is_proforma=False)
            invoice = get_object_or_404(qs, pk=invoice_id)
            source = {"standalone_id" if manual else "draft_id": invoice.pk}
            debit = CustomerInvoiceDebit.objects.select_for_update().filter(**source).first()
            if action == "unpost":
                if debit and debit.active:
                    debit.active = False
                    debit.revoked_at = timezone.now()
                    debit.revoked_by = request.user
                    debit.save(update_fields=["active", "revoked_at", "revoked_by"])
                    CustomerInvoiceCariEvent.objects.create(debit=debit, action="UNPOST", actor=request.user, amount=debit.amount, currency=debit.currency)
                messages.success(request, "Cari kayıt geri alındı; fatura ve dış muhasebe kayıtları korunuyor.", extra_tags="invoice_notice")
                return dest
            if debit and debit.active:
                messages.info(request, "Fatura zaten cariye kaydedilmiş.", extra_tags="invoice_notice")
                return dest
            customer = Musteri.objects.select_for_update().get(pk=invoice.customer_id)
            card_currency(customer, invoice.currency)
            if _invoice_release_date(invoice):
                raise ValueError("Fatura aktarım tarihi henüz gelmedi.")
            total, items = debit_snapshot(invoice, manual)
            _assign_shared_ft_number(**({"manual": invoice} if manual else {"draft": invoice}))
            debit, _ = CustomerInvoiceDebit.objects.update_or_create(**source, defaults=dict(
                customer=customer, invoice_date=invoice.invoice_date, ft_number=invoice.shared_number.number,
                currency=invoice.currency, amount=total, items=items, active=True,
                posted_at=timezone.now(), posted_by=request.user, revoked_at=None, revoked_by=None))
            if not manual and not invoice.cari_separated:
                invoice.cari_separated = True
                invoice.save(update_fields=["cari_separated"])
            CustomerInvoiceCariEvent.objects.create(debit=debit, action="POST", actor=request.user, amount=total, currency=invoice.currency)
    except (ValueError, InvalidOperation, IntegrityError) as exc:
        messages.error(request, str(exc) if isinstance(exc, ValueError) else "Cari işlem kaydedilemedi; faturayı kontrol edin.", extra_tags="invoice_notice")
    else:
        messages.success(request, "Fatura müşterinin carisine kaydedildi.", extra_tags="invoice_notice")
    return dest


@login_required
@require_POST
def invoice_cari_action(request, invoice_id):
    return _apply(request, invoice_id)


@login_required
@require_POST
def standalone_cari_action(request, invoice_id):
    return _apply(request, invoice_id, manual=True)
