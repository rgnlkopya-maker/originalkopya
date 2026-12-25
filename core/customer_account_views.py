from decimal import Decimal
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.shortcuts import redirect
from django.views.decorators.http import require_http_methods
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.urls import reverse
from app_settings.access import has_full_access, customer_scope_allows
from product_cards.invoice_models import CustomerInvoiceDebit
from .models import Musteri
from .party_payment_views import PartyPaymentForm, save_payment, settlement_rows
from .cari_instruments import instrument_rows
from .party_account import render_account

@login_required
@require_http_methods(["GET","POST"])
def customer_account(request, customer_id):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Cari hesap hareketlerini görme yetkiniz yok.")
    customer = get_object_or_404(Musteri, pk=customer_id)
    if not customer_scope_allows(request.user, customer):
        return HttpResponseForbidden("Bu müşteriyi görme yetkiniz yok.")
    payment_form = PartyPaymentForm(request.POST if request.method=="POST" else None, party=customer)
    if request.method=="POST" and payment_form.is_valid():
        try:
            created = save_payment(customer, request.user, payment_form.cleaned_data)
        except ValueError as exc:
            payment_form.add_error(None,str(exc))
        else:
            messages.success(request,"Tahsilat cari hesaba ve kasaya kaydedildi." if created else "Bu tahsilat zaten kayıtlı.")
            return redirect("customer_account",customer_id=customer.pk)
    debits = CustomerInvoiceDebit.objects.filter(customer=customer, active=True).select_related("draft", "standalone")
    rows = []
    for debit in debits.order_by("-invoice_date", "-pk"):
        invoice = debit.draft or debit.standalone
        rows.append(dict(date=debit.invoice_date, sequence_at=debit.posted_at, kind="Satış faturası", reference=f"FT-{debit.ft_number}",
                         invoice_link=reverse("invoice_detail" if debit.draft_id else "standalone_invoice_edit", kwargs={"invoice_id":invoice.pk}),
                         due=invoice.due_date, status="Cariye Aktarıldı", amount=debit.amount, currency=debit.currency, debit_items=debit.items))
    rows.extend(settlement_rows(customer))
    rows.extend(instrument_rows(customer))
    rows.sort(key=lambda r:r["date"], reverse=True)
    balance = sum((r["amount"] for r in rows), Decimal(0))
    return render_account(request, rows, template="customers/account.html", name=customer.ad,
                          customer=customer, current_balance=balance, show_customer_payment_actions=customer.aktif and bool(customer.currency), payment_form=payment_form if customer.aktif and customer.currency else None)
