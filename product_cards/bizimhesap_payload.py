"""Build BizimHesap AddInvoice JSON locally. This module performs no HTTP writes."""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import os
from .external_invoice_line_label import external_invoice_item_label

CURRENCIES = {"TRY": "TL", "TL": "TL", "USD": "USD", "EUR": "EUR", "GBP": "GBP", "CHF": "CHF"}


def money(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def build_invoice_payload(invoice, lines, mapping, firm_id):
    """Return (payload, blockers); never create remote customers, invoices or collections."""
    blockers = []
    if not mapping:
        blockers.append("Cari eşleştirmesi eksik.")
    if not firm_id:
        blockers.append("FirmId tanımlı değil.")
    due_date = invoice.due_date or invoice.invoice_date
    if due_date < invoice.invoice_date:
        blockers.append("Vade tarihi fatura tarihinden önce.")
    currency = CURRENCIES.get(invoice.currency)
    if not currency:
        blockers.append("Para birimi desteklenmiyor.")
    # AddInvoice requires the invoice address even when customerId is mapped.
    # Do not update the remote customer's master record separately.
    detail = getattr(invoice.customer, "customer_detail", None) if invoice.customer_id else None
    invoice_address = (
        (getattr(detail, "fatura_adresi", "") or "").strip()
        or (getattr(detail, "adres", "") or "").strip()
    )
    if not invoice_address:
        blockers.append("Müşteri fatura adresi ve genel adresi boş; BizimHesap'a gönderim engellendi.")
    customer_title = ((getattr(detail, "resmi_unvan", "") or "").strip()
                      or (invoice.customer.ad or "").strip())
    if not lines:
        blockers.append("Fatura satırı yok.")
    if getattr(invoice, "status", "DRAFT") not in ("DRAFT", "FINAL"):
        blockers.append("Fatura durumu aktarım için uygun değil.")
    use_abiye_card = os.environ.get("BIZIMHESAP_ABIYE_CARD_ENABLED", "true") == "true"
    details = []
    for line in lines:
        price = money(line.price if getattr(line, "order", None) else line.unit_price)
        rate = Decimal(line.vat_rate)
        if not price.is_finite() or price < 0 or not rate.is_finite() or rate < 0 or rate > 100:
            blockers.append("Geçersiz fiyat veya KDV.")
            continue
        order = getattr(line, "order", None)
        if order and (order.para_birimi or "TRY") != invoice.currency:
            blockers.append("Sipariş ve fatura para birimleri farklı; aktarım engellendi.")
        product_name = str(order.urun_kodu if order else line.description or "").strip()
        if not product_name:
            blockers.append("Ürün kodu eksik.")
            continue
        full_label = external_invoice_item_label(line)
        line_note = ""
        if order:
            color = str(getattr(order, "renk", "") or "").strip()
            size = str(getattr(order, "beden", "") or "").strip()
            if not color or not size:
                blockers.append(
                    "Eksik ürün açıklaması (" + product_name +
                    "): renk ve beden tamamlanmadan BizimHesap'a aktarılmaz."
                )
                continue
            # Keep the display text in productName only. Repeating it as the
            # catalogue key can surface the same text twice in BizimHesap.
            # A stable key per complete label still prevents one color, size,
            # or customer reference from picking another's catalogue entry.
            if use_abiye_card:
                # Only for a non-inventory integration verified to preserve per-line notes.
                product_id = product_description = "Abiye"
                line_note = full_label
            else:
                product_id = "MOLI-" + sha256(full_label.encode("utf-8")).hexdigest()[:24]
                product_description = full_label
        else:
            # Keep manual-line mapping unchanged; unrelated to this fix.
            product_id = product_name
            product_description = full_label
        tax = money(price * rate / Decimal("100"))
        details.append({
            "productId": product_id,
            "productName": product_description,
            "note": line_note,
            "taxRate": str(rate),
            "quantity": str(line.quantity) if order is None else 1,
            "unitPrice": str(price),
            "grossPrice": str(money(price * (line.quantity if order is None else 1))),
            "discount": "0.00",
            "net": str(money(price * (line.quantity if order is None else 1))),
            "tax": str(money(tax * (line.quantity if order is None else 1))),
            "total": str(money((price + tax) * (line.quantity if order is None else 1))),
        })
    if any(problem != "FirmId tanımlı değil." for problem in blockers):
        return None, list(dict.fromkeys(blockers))
    net = money(sum((Decimal(x["net"]) for x in details), Decimal("0")))
    tax = money(sum((Decimal(x["tax"]) for x in details), Decimal("0")))
    return {
        "firmId": firm_id,
        "invoiceType": 3,
        **({"invoiceNo": invoice.official_number.strip()} if (invoice.official_number or "").strip() else {}),
        "note": "MoliApp fatura taslağı FT-" + str(invoice.pk),
        "dates": {
            "invoiceDate": invoice.invoice_date.isoformat(),
            "dueDate": due_date.isoformat(),
        },
        "customer": {
            "customerId": mapping.external_customer_id,
            "title": customer_title,
            "address": invoice_address,
            "taxOffice": (getattr(detail, "vergi_dairesi", "") or "").strip(),
            "taxNo": (getattr(detail, "vergi_numarasi", "") or "").strip(),
        },
        "details": details,
        "amounts": {
            "currency": currency,
            "gross": str(net),
            "discount": "0.00",
            "net": str(net),
            "tax": str(tax),
            "total": str(money(net + tax)),
        },
    }, list(dict.fromkeys(blockers))
