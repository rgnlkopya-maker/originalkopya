from decimal import Decimal

from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import Order, ProductCost, UrunKod
from .models import ExchangeRate, OrderFinancialSnapshot, ProductCard, ShipmentFinancialSnapshot, amount_to_try


@receiver(post_save, sender=UrunKod)
def ensure_product_card(sender, instance, **kwargs):
    ProductCard.objects.get_or_create(urun=instance)


def _convert_to_try(amount, currency, usd_rate, rates):
    """Convert an order amount using the corresponding exchange rate."""
    if amount is None:
        return None
    currency = (currency or "TRY").upper()
    if currency == "TRY":
        return Decimal(amount)
    rate = usd_rate if currency == "USD" else getattr(rates, currency.lower() + "_try", None) if currency in ("EUR", "GBP") else None
    return Decimal(amount) * Decimal(rate) if rate and Decimal(rate) > 0 else None


def _money2(value):
    return value.quantize(Decimal("0.01")) if value is not None else None


@receiver(post_save, sender=Order)
def sync_order_financial_snapshot(sender, instance, created, **kwargs):
    """Keep the detail-page finance summary in sync with the current order price.

    Product cost continues to follow the active cost until shipment. After shipment only
    the cost stays frozen; later sale-price edits still refresh the displayed price/profit.
    """
    rate_obj = ExchangeRate.objects.order_by("-rate_date", "-fetched_at").first()
    usd_try = rate_obj.usd_try if rate_obj else None

    sale = Decimal(instance.satis_fiyati) if instance.satis_fiyati is not None else None
    sale_currency = instance.para_birimi or "TRY"
    sale_tl = _convert_to_try(sale, sale_currency, usd_try, rate_obj)

    product_cost = ProductCost.objects.filter(
        urun_kodu__iexact=(instance.urun_kodu or ""),
        is_active=True,
    ).first()

    cost = None
    cost_currency = instance.maliyet_para_birimi or "TRY"
    if instance.maliyet_override is not None:
        cost = Decimal(instance.maliyet_override)
    elif product_cost is not None:
        cost = Decimal(product_cost.maliyet)
        cost_currency = product_cost.para_birimi or "TRY"
        if instance.maliyet_uygulanan is None or Decimal(instance.maliyet_uygulanan or 0) == 0:
            Order.objects.filter(pk=instance.pk).update(
                maliyet_uygulanan=product_cost.maliyet,
                maliyet_para_birimi=cost_currency,
            )
    elif instance.maliyet_uygulanan is not None and Decimal(instance.maliyet_uygulanan or 0) != 0:
        cost = Decimal(instance.maliyet_uygulanan)

    cost_tl = None
    if cost is not None:
        effective_cost = max(Decimal("0"), cost + Decimal(instance.ekstra_maliyet or 0) - Decimal(instance.maliyet_indirimi or 0))
        cost_tl = _convert_to_try(effective_cost, cost_currency, usd_try, rate_obj)

    profit = sale_tl - cost_tl if sale_tl is not None and cost_tl is not None else None
    profit_rate = (profit / sale_tl * Decimal("100")) if profit is not None and sale_tl else None

    snapshot, was_created = OrderFinancialSnapshot.objects.get_or_create(
        order=instance,
        defaults={
            "usd_try": usd_try,
            "satis_fiyati": sale,
            "satis_para_birimi": sale_currency,
            "satis_tl": _money2(sale_tl),
            "maliyet_tl": _money2(cost_tl),
            "beklenen_kar_tl": _money2(profit),
            "beklenen_kar_orani": _money2(profit_rate),
        },
    )
    # Snapshot yeni oluşmuş olsa bile devam et. Sipariş daha önce sevk edildiyse
    # ShipmentFinancialSnapshot satış tarafı da aynı kayıtta senkronlanmalıdır.
    snapshot.usd_try = snapshot.usd_try or usd_try
    conversion_rate = snapshot.usd_try or usd_try
    sale_tl = _convert_to_try(sale, sale_currency, conversion_rate, rate_obj)
    shipped = ShipmentFinancialSnapshot.objects.filter(order=instance).exists()

    if shipped:
        # Sevkiyat aninda kilitlenen maliyet, sonraki urun karti / kur
        # degisiklikleri veya siparis kaydetme islemleriyle degistirilemez.
        shipment_snapshot = ShipmentFinancialSnapshot.objects.filter(order=instance).first()
        if shipment_snapshot is not None:
            from .shipment_fx import shipment_sale_to_try
            shipment_sale_tl = shipment_sale_to_try(shipment_snapshot, sale, sale_currency)
            shipment_total_cost_tl = shipment_snapshot.toplam_maliyet_tl
            shipment_profit = (
                shipment_sale_tl - shipment_total_cost_tl
                if shipment_sale_tl is not None and shipment_total_cost_tl is not None
                else None
            )
            shipment_profit_rate = (
                shipment_profit / shipment_sale_tl * Decimal("100")
                if shipment_profit is not None and shipment_sale_tl
                else None
            )
            # Satis duzeltmeleri desteklenir; maliyet snapshot alanlari korunur.
            shipment_snapshot.satis_fiyati = sale
            shipment_snapshot.satis_para_birimi = sale_currency
            shipment_snapshot.satis_tl = _money2(shipment_sale_tl)
            shipment_snapshot.gerceklesen_kar_tl = _money2(shipment_profit)
            shipment_snapshot.gerceklesen_kar_orani = _money2(shipment_profit_rate)
            shipment_snapshot.save(update_fields=[
                "satis_fiyati", "satis_para_birimi", "satis_tl",
                "gerceklesen_kar_tl", "gerceklesen_kar_orani",
            ])
            cost_tl = shipment_total_cost_tl
    elif cost is not None:
            effective_cost = max(Decimal("0"), cost + Decimal(instance.ekstra_maliyet or 0) - Decimal(instance.maliyet_indirimi or 0))
            cost_tl = _convert_to_try(effective_cost, cost_currency, conversion_rate, rate_obj)
    elif cost is not None:
        effective_cost = max(Decimal("0"), cost + Decimal(instance.ekstra_maliyet or 0) - Decimal(instance.maliyet_indirimi or 0))
        cost_tl = _convert_to_try(effective_cost, cost_currency, conversion_rate, rate_obj)

    profit = sale_tl - cost_tl if sale_tl is not None and cost_tl is not None else None
    profit_rate = (profit / sale_tl * Decimal("100")) if profit is not None and sale_tl else None

    snapshot.satis_fiyati = sale
    snapshot.satis_para_birimi = sale_currency
    snapshot.satis_tl = _money2(sale_tl)
    snapshot.maliyet_tl = _money2(cost_tl)
    snapshot.beklenen_kar_tl = _money2(profit)
    snapshot.beklenen_kar_orani = _money2(profit_rate)
    snapshot.save(update_fields=[
        "usd_try",
        "satis_fiyati",
        "satis_para_birimi",
        "satis_tl",
        "maliyet_tl",
        "beklenen_kar_tl",
        "beklenen_kar_orani",
    ])


@receiver(post_save, sender=Order)
def sync_unexported_invoice_line_from_order(sender, instance, created, update_fields=None, **kwargs):
    """Keep a local draft invoice aligned with edited order price/VAT.

    Sent or uncertain transfers are immutable: never rewrite external invoice snapshots.
    Queryset.update avoids recursion through the Order save signal.
    """
    if created:
        return
    if update_fields is not None and not {"satis_fiyati", "vat_rate"}.intersection(update_fields):
        return
    from .invoice_models import InvoiceLine, BizimHesapInvoiceTransfer, ParasutInvoiceTransfer
    from django.db.models import Exists, OuterRef
    blocked_bh = BizimHesapInvoiceTransfer.objects.filter(
        invoice_id=OuterRef("invoice_id"), status__in=("SENDING", "SENT", "UNKNOWN")
    )
    blocked_ps = ParasutInvoiceTransfer.objects.filter(
        invoice_id=OuterRef("invoice_id"), status__in=("SENDING", "UNKNOWN")
    )
    line = (InvoiceLine.objects.filter(order_id=instance.pk, invoice__status="DRAFT").exclude(invoice__customer_debit__active=True)
            .annotate(bh_blocked=Exists(blocked_bh), ps_blocked=Exists(blocked_ps))
            .filter(bh_blocked=False, ps_blocked=False))
    changed_invoice_ids = list(line.filter(invoice__parasut_transfer__status="SENT").values_list("invoice_id", flat=True))
    if changed_invoice_ids:
        ParasutInvoiceTransfer.objects.filter(invoice_id__in=changed_invoice_ids).update(needs_sync=True)
    line.update(price=instance.satis_fiyati if instance.satis_fiyati is not None else Decimal("0"),
                vat_rate=instance.vat_rate if instance.vat_rate is not None else Decimal("0"))


@receiver(post_save, sender=Order)
def sync_invoice_currency_from_order(sender, instance, created, update_fields=None, **kwargs):
    """Keep MoliApp draft invoice currency consistent with its orders.

    Different currencies never share a draft; no external accounting API is called.
    """
    if created or (update_fields is not None and "para_birimi" not in update_fields):
        return
    from django.db import transaction
    from .invoice_models import InvoiceDraft, InvoiceLine, CustomerInvoiceDebit
    new_currency = instance.para_birimi or "TRY"
    with transaction.atomic():
        for line in InvoiceLine.objects.select_for_update().filter(order_id=instance.pk, invoice__status="DRAFT").exclude(invoice_id__in=CustomerInvoiceDebit.objects.filter(active=True,draft_id__isnull=False).values("draft_id")).select_related("invoice"):
            invoice = InvoiceDraft.objects.select_for_update().get(pk=line.invoice_id)
            if invoice.currency == new_currency:
                continue
            other_lines = InvoiceLine.objects.filter(invoice_id=invoice.pk).exclude(pk=line.pk)
            if not other_lines.exists():
                existing = InvoiceDraft.objects.filter(
                    customer_id=invoice.customer_id, invoice_date=invoice.invoice_date,
                    currency=new_currency, status="DRAFT", cari_separated=False
                ).exclude(pk=invoice.pk).first()
                if existing:
                    line.invoice_id = existing.pk
                    line.save(update_fields=["invoice"])
                else:
                    invoice.currency = new_currency
                    invoice.save(update_fields=["currency", "updated_at"])
            else:
                target, _ = InvoiceDraft.objects.get_or_create(
                    customer_id=invoice.customer_id, invoice_date=invoice.invoice_date,
                    currency=new_currency, status="DRAFT", cari_separated=False,
                    defaults={"created_by_id": invoice.created_by_id},
                )
                line.invoice_id = target.pk
                line.save(update_fields=["invoice"])
