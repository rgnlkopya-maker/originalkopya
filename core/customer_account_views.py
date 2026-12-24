from decimal import Decimal
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.urls import reverse
from app_settings.access import has_full_access, customer_scope_allows
from product_cards.invoice_models import CustomerInvoiceDebit
from .models import Musteri
from .party_account import render_account

@login_required
def customer_account(request, customer_id):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Cari hesap hareketlerini görme yetkiniz yok.")
    customer = get_object_or_404(Musteri, pk=customer_id)
    if not customer_scope_allows(request.user, customer):
        return HttpResponseForbidden("Bu müşteriyi görme yetkiniz yok.")
    debits = CustomerInvoiceDebit.objects.filter(customer=customer, active=True).select_related("draft", "standalone")
    rows = []
    for debit in debits.order_by("-invoice_date", "-pk"):
        invoice = debit.draft or debit.standalone
        rows.append(dict(date=debit.invoice_date, kind="Satış faturası", reference=f"FT-{debit.ft_number}",
                         invoice_link=reverse("invoice_detail" if debit.draft_id else "standalone_invoice_edit", kwargs={"invoice_id":invoice.pk}),
                         due=invoice.due_date, status="Cariye Aktarıldı", amount=debit.amount, currency=debit.currency, debit_items=debit.items))
    balance = sum((d.amount for d in debits), Decimal(0))
    return render_account(request, rows, template="customers/account.html", name=customer.ad,
                          customer=customer, current_balance=balance, show_customer_payment_actions=False)
