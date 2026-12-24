from datetime import date
from io import BytesIO
from uuid import UUID
from zoneinfo import ZoneInfo

from django.apps import apps
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, TextField
from django.db.models.functions import Cast
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from urllib.parse import urlencode

from .business_history import SPECS, can_view_history
from .business_history_models import BusinessChange

DERIVED_CATEGORIES = {"Föy ürün satırı", "Sipariş finans hareketi", "Fatura kalemi"}
# The existing salary password gate is stricter than a normal manager login.
# Keep new payroll and opening-balance amounts behind that SAME gate, including export.
PAYROLL_CATEGORIES = {"Maaş tanımı", "Maaş dönemi", "Maaş / avans ödemesi",
    "Maaş ücret dönemi", "Planlanan maaş / avans", "Kasa açılış bakiyesi"}
TARGETS = {
    "Supplier": ("suppliers.Supplier", "supplier_detail"),
    "PurchaseInvoice": ("suppliers.PurchaseInvoice", "purchase_invoice_detail"),
    "Order": ("core.Order", "order_detail"),
    "Musteri": ("core.Musteri", "customer_edit"),
    "ProductCard": ("product_cards.ProductCard", "product_card_detail"),
    "ShowroomDraft": ("product_cards.ShowroomDraft", "showroom_detail_page"),
    "InvoiceDraft": ("product_cards.InvoiceDraft", "invoice_detail"),
    "StandaloneInvoice": ("product_cards.StandaloneInvoice", "standalone_invoice_edit"),
    "NegotiableInstrument": ("core.NegotiableInstrument", "instrument_detail"),
    "User": ("auth.User", "employee_detail"),
    "CashEntry": ("core.CashEntry", "cash_page"),
}
EXPORT_LIMIT = 5000
ZONE = ZoneInfo("Europe/Istanbul")


def _day(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _operation(value):
    try:
        return UUID(value) if value else None
    except ValueError:
        return None


def _link_targets(entries, base_query):
    groups = {}
    for entry in entries:
        if entry.target_id and entry.target_model in TARGETS:
            groups.setdefault(entry.target_model, set()).add(entry.target_id)
    existing = {}
    for kind, ids in groups.items():
        model, _ = TARGETS[kind]
        fields = {
            "StandaloneInvoice": ["pk", "is_proforma"],
            "ShowroomDraft": ["pk", "status"],
            "CashEntry": ["pk", "cashbook", "currency", "date"],
            "PurchaseInvoice": ["pk", "deleted_at"],
        }.get(kind, ["pk"])
        existing[kind] = {row[0]: row[1:] for row in apps.get_model(model).objects.filter(pk__in=ids).values_list(*fields)}
    counts = {
        row["operation_id"]: row["count"]
        for row in base_query.filter(operation_id__in={e.operation_id for e in entries if e.operation_id})
            .order_by().values("operation_id").annotate(count=Count("id"))
    }
    for entry in entries:
        entry.operation_count = counts.get(entry.operation_id, 0)
        if entry.target_id in existing.get(entry.target_model, {}):
            route = TARGETS[entry.target_model][1]
            attrs = existing[entry.target_model][entry.target_id]
            if entry.target_model == "PurchaseInvoice" and attrs[0]:
                continue
            if entry.target_model == "StandaloneInvoice" and attrs[0]:
                route = "proforma_invoice_edit"
            if entry.target_model == "ShowroomDraft" and attrs[0] == "DRAFT":
                # The saved-folio detail endpoint does not accept an active draft.
                continue
            if entry.target_model == "CashEntry":
                cashbook, currency, day = attrs
                entry.target_url = f"{reverse(route)}?{urlencode({'defter': cashbook, 'kasa': currency, 'gun': day.isoformat()})}"
            else:
                entry.target_url = reverse(route, args=[entry.target_id])


def _excel(entries):
    if entries.count() > EXPORT_LIMIT:
        return HttpResponseBadRequest(f"Excel aktarımı en fazla {EXPORT_LIMIT} kayıt içerir. Tarih veya diğer filtrelerle listeyi daraltın.")
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Değişiklik Geçmişi")
    sheet.freeze_panes = "A2"
    sheet.append(["Geçmiş no", "Tarih", "Hesap", "Personel görünümü", "Konu", "İşlem", "Kayıt", "Açıklama", "İşlem grubu", "Alan", "Önceki değer", "Yeni değer"])
    for item in entries.iterator(chunk_size=200):
        prefix = [item.pk, timezone.localtime(item.created_at, ZONE).strftime("%d.%m.%Y %H:%M:%S"),
            item.actor, item.preview_actor, item.category, item.get_action_display(),
            item.record_ref, item.record_label, str(item.operation_id or "")]
        for field in item.fields or [{}]:
            if not isinstance(field, dict):
                continue
            before, after = field.get("before", ""), field.get("after", "")
            if field.get("private"):
                before, after = "", "İçeriği kayda alınmadı"
            elif item.action == "deleted":
                before, after = after, ""
            row = prefix + [field.get("label", ""), before, after]
            # Force text cells: no formula injection, hyperlinks, or external DDE links.
            cells = []
            for val in row:
                cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", str(val)))
                cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
    data = BytesIO()
    book.save(data)
    result = HttpResponse(data.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    result["Content-Disposition"] = 'attachment; filename="degisiklik-gecmisi.xlsx"'
    return result


@login_required
@require_safe
@never_cache
def business_history(request, payroll=False):
    if not can_view_history(request):
        return HttpResponseForbidden("Bu sayfayı yalnızca patron ve müdür hesapları görebilir.")
    # Verify permission here too, even if middleware is ever bypassed or reused.
    if payroll:
        from attendance.salary_security import SalaryPasswordGateMiddleware as Gate
        last = request.session.get(Gate.ACTIVITY_KEY)
        if (request.session.get(Gate.VERIFIED_SESSION_KEY) != request.user.pk
                or not isinstance(last, (int, float)) or timezone.now().timestamp() - last >= Gate.IDLE_SECONDS):
            return HttpResponseForbidden("Maaş geçmişi için maaş bölümüne şifreyle giriş yapın.")
    query = request.GET.get("q", "").strip()[:120]
    action = request.GET.get("action", "")
    start = _day(request.GET.get("start", ""))
    end = _day(request.GET.get("end", ""))
    all_categories = {category for category, _ in SPECS.values()} | DERIVED_CATEGORIES
    categories = sorted(PAYROLL_CATEGORIES if payroll else all_categories - PAYROLL_CATEGORIES)
    category = request.GET.get("category", "")
    actor = request.GET.get("actor", "").strip()[:160]
    operation = _operation(request.GET.get("operation", ""))
    base = BusinessChange.objects.filter(category__in=PAYROLL_CATEGORIES) if payroll else BusinessChange.objects.exclude(category__in=PAYROLL_CATEGORIES)
    actor_choices = base.order_by("actor").values_list("actor", flat=True).distinct()
    entries = base
    if operation:
        entries = entries.filter(operation_id=operation)
    if category in categories:
        entries = entries.filter(category=category)
    if actor:
        entries = entries.filter(actor=actor)
    if query:
        entries = entries.annotate(history_fields_text=Cast("fields", TextField())).filter(
            Q(history_fields_text__icontains=query) | Q(category__icontains=query) | Q(actor__icontains=query) |
            Q(preview_actor__icontains=query) | Q(record_ref__icontains=query) | Q(record_label__icontains=query))
    if action in {"added", "edited", "deleted"}:
        entries = entries.filter(action=action)
    with timezone.override(ZONE):
        if start:
            entries = entries.filter(created_at__date__gte=start)
        if end:
            entries = entries.filter(created_at__date__lte=end)
        if request.GET.get("export") == "xlsx":
            return _excel(entries)
        page = Paginator(entries, 40).get_page(request.GET.get("page"))
        _link_targets(page.object_list, base)
        params = request.GET.copy()
        params.pop("page", None)
        params.pop("export", None)
        return render(request, "core/business_history.html", {
            "entries": page, "categories": categories, "selected_category": category, "query": query,
            "selected_action": action, "start": start, "end": end, "actor_choices": actor_choices,
            "selected_actor": actor, "operation": operation, "payroll": payroll,
            "history_url": reverse("business_history_payroll" if payroll else "business_history"),
            "page_params": params.urlencode(),
        })
