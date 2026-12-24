from urllib.parse import urlencode
from calendar import monthrange
from datetime import date, timedelta
from types import SimpleNamespace

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from attendance.models import AnnualLeaveOpeningUsage, AttendanceRecord, EmployeeHRProfile
from app_settings.models import UserAccess
from app_settings.access import has_feature_access, has_access, has_full_access
from app_settings.permission_registry import FEATURE_GROUPS
from core.models import OrderEvent, UserProfile
from core.services.annual_leave import earned_annual_leave
from core.services.order_status import FINANCIAL_STAGES, STATUS_LABELS
from core.services.sewing_rules import DETAILED_SEWING_STAGES, sewing_substage_label
from quality_tracking.models import QualityIssue

User = get_user_model()
TEAM_CHOICES = list(UserProfile.GOREV_SECENEKLERI)

for value, label in [("modelleme", "Modelleme"), ("utucu", "Ütücü"), ("yardimci", "Yardımcı Eleman")]:
    if not any(existing == value for existing, _label in TEAM_CHOICES):
        TEAM_CHOICES.append((value, label))

def _is_manager(user): return has_access(user, "can_manage_users")
def _service_parts(start, today):
    if not start or start > today: return 0,0,0
    years=today.year-start.year; anniversary=date(today.year,start.month,min(start.day,monthrange(today.year,start.month)[1]))
    if anniversary>today: years-=1
    anchor_year=start.year+years; anchor=date(anchor_year,start.month,min(start.day,monthrange(anchor_year,start.month)[1])); months=0; cursor=anchor
    while True:
        month=cursor.month+1; year=cursor.year
        if month==13: month=1; year+=1
        nxt=date(year,month,min(start.day,monthrange(year,month)[1]))
        if nxt>today: break
        months+=1; cursor=nxt
    return years,months,(today-cursor).days

def _selected_range(request,today,employment_start=None,employment_end=None):
    effective_today=min(today,employment_end) if employment_end else today; preset=request.GET.get("preset","this_month"); start_raw=request.GET.get("start","").strip(); end_raw=request.GET.get("end","").strip()
    if start_raw or end_raw:
        try:
            start=date.fromisoformat(start_raw) if start_raw else effective_today; end=date.fromisoformat(end_raw) if end_raw else effective_today
            if start>end:start,end=end,start
            return start,min(end,effective_today),"custom"
        except ValueError:pass
    if preset=="today":return effective_today,effective_today,preset
    if preset=="yesterday":
        yesterday=effective_today-timedelta(days=1);return yesterday,yesterday,preset
    if preset=="this_week":return effective_today-timedelta(days=effective_today.weekday()),effective_today,preset
    if preset=="last_month":
        first_this_month=effective_today.replace(day=1);end=first_this_month-timedelta(days=1);return end.replace(day=1),end,preset
    if preset=="this_year":return effective_today.replace(month=1,day=1),effective_today,preset
    if preset=="all":return employment_start or date(2000,1,1),effective_today,preset
    return effective_today.replace(day=1),effective_today,"this_month"


def _group_employee_work(activity_items):
    """Newest order first; all selected activity for that order stays together."""
    groups = {}
    for item in activity_items:
        day = timezone.localtime(item.timestamp).date()
        group = groups.setdefault(item.order.pk, {
            "order": item.order, "days": {}, "event_count": 0,
        })
        group["days"].setdefault(day, []).append(item)
        group["event_count"] += 1
    for group in groups.values():
        days = group["days"]
        group["days"] = [
            {"date": day, "events": sorted(days[day], key=lambda item: (
                item.timestamp, item.is_quality, item.source_id,
            ))}
            for day in sorted(days, reverse=True)
        ]
    return list(groups.values())


def _employee_work_query(preset, start, end, mode):
    params = {"preset": preset, "work_mode": mode}
    if preset == "custom":
        params.update(start=start.isoformat(), end=end.isoformat())
    return urlencode(params)


def _event_label(stage,value,description=None):
    if stage in DETAILED_SEWING_STAGES:
        label = sewing_substage_label(stage,value,description)
        if label:
            return label
    return STATUS_LABELS.get((stage,value),f"{(stage or '').replace('_durum','').replace('_',' ').title()} → {(value or '').replace('_',' ').title()}")

@login_required
def preview_user(request, user_id):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Bu işlem yalnızca Patron/Müdür için kullanılabilir.")
    target = get_object_or_404(User, pk=user_id, is_active=True)
    if has_full_access(target):
        messages.info(request, "Patron/Müdür hesabını ayrıca önizlemeye gerek yok.")
        return redirect("employee_detail", user_id=target.id)
    request.session["moli_preview_user_id"] = target.id
    request.session.modified = True
    return redirect("order_list")


@login_required
def preview_user_exit(request):
    real_user = getattr(request, "real_user", request.user)
    if not has_full_access(real_user):
        return HttpResponseForbidden("Bu işlem yalnızca Patron/Müdür için kullanılabilir.")
    request.session.pop("moli_preview_user_id", None)
    request.session.modified = True
    return redirect("user_management")


@login_required
def user_management_view(request):
    if not _is_manager(request.user):return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    all_users=User.objects.exclude(username__iexact="patron").order_by("username");departed_users=all_users.filter(Q(is_active=False)|Q(hr_profile__employment_end_date__isnull=False)).distinct();users=all_users.exclude(pk__in=departed_users.values_list("pk",flat=True));profiles={p.user_id:p for p in UserProfile.objects.filter(user__in=all_users)};hr_profiles={p.user_id:p for p in EmployeeHRProfile.objects.filter(user__in=all_users)}
    if request.method=="POST":
        action=request.POST.get("action","").strip()
        if action=="create_user":
            username=request.POST.get("username","").strip();password=request.POST.get("password","").strip();role=request.POST.get("role","").strip();gorev=request.POST.get("gorev","yok").strip();first_name=request.POST.get("first_name","").strip();last_name=request.POST.get("last_name","").strip()
            if not username or not password or not role:messages.error(request,"Kullanıcı adı, şifre ve rol zorunludur.");return redirect("user_management")
            if User.objects.filter(username=username).exists():messages.warning(request,f"{username} zaten mevcut ⏸️");return redirect("user_management")
            user=User.objects.create_user(username=username,password=password,first_name=first_name,last_name=last_name)
            if role in {"personel","mudur","patron"}:group,_=Group.objects.get_or_create(name=role);user.groups.add(group)
            valid_gorevler={value for value,_label in TEAM_CHOICES};profile,_=UserProfile.objects.get_or_create(user=user);profile.gorev=gorev if gorev in valid_gorevler else "yok";profile.save()
            def new_date(name):
                raw=request.POST.get(name,"").strip();return date.fromisoformat(raw) if raw else None
            hr=EmployeeHRProfile.objects.create(user=user,phone_number=request.POST.get("phone_number","").strip(),national_id=request.POST.get("national_id","").strip(),emergency_contact_name=request.POST.get("emergency_contact_name","").strip(),emergency_contact_phone=request.POST.get("emergency_contact_phone","").strip(),employment_start_date=new_date("employment_start_date"),employment_end_date=new_date("employment_end_date"),sgk_start_date=new_date("sgk_start_date"))
            if hr.employment_end_date:user.is_active=False;user.save(update_fields=["is_active"])
            messages.success(request,f"{user.get_full_name() or username} eklendi ✅");return redirect("user_management")
        if action=="unlock_login":
            # Only the patron may issue a temporary one-time login retry.
            actor = getattr(request, "real_user", request.user)
            if not (actor.is_superuser or actor.groups.filter(name="patron").exists()):
                return HttpResponseForbidden("Giriş kilidini yalnızca patron kaldırabilir.")
            target = get_object_or_404(User, pk=request.POST.get("user_id"), is_active=True)
            if target.is_superuser or target.groups.filter(name__in=["patron", "mudur"]).exists():
                messages.error(request, "Yönetici hesaplarının kilidi bu ekrandan kaldırılamaz.")
                return redirect("user_management")
            from core.login_security import grant_one_time_login_attempt
            from django.contrib.admin.models import LogEntry, CHANGE
            from django.contrib.contenttypes.models import ContentType
            grant_one_time_login_attempt(target.username)
            LogEntry.objects.log_action(
                user_id=actor.pk,
                content_type_id=ContentType.objects.get_for_model(User).pk,
                object_id=str(target.pk),
                object_repr=target.username[:200],
                action_flag=CHANGE,
                change_message="Patron, tek kullanımlık giriş kilidi açma izni verdi (5 dakika).",
            )
            messages.success(request, f"{target.get_full_name() or target.username} için 5 dakika geçerli tek giriş denemesi açıldı. Doğru şifre gereklidir.")
            return redirect("user_management")
        if action=="reset_password":
            if not has_feature_access(request.user, "critical.reset_password"):
                return HttpResponseForbidden("Şifre sıfırlama yetkiniz yok.")
            u=get_object_or_404(User,pk=request.POST.get("user_id"));new_password=request.POST.get("new_password","").strip()
            if new_password:u.set_password(new_password);u.save();messages.success(request,f"{u.username} için şifre güncellendi 🔐")
            else:messages.error(request,"Yeni şifre boş olamaz.")
            return redirect("user_management")
        if action=="update_gorev":
            u=get_object_or_404(User,pk=request.POST.get("user_id"));profile,_=UserProfile.objects.get_or_create(user=u);gorev=request.POST.get("gorev","yok").strip();valid_gorevler={value for value,_label in TEAM_CHOICES};profile.gorev=gorev if gorev in valid_gorevler else "yok";profile.save();messages.success(request,f"{u.username} görevi güncellendi 🏷️");return redirect("user_management")
        if action=="delete_user":
            if not has_feature_access(request.user, "critical.delete_user"):
                return HttpResponseForbidden("Kullanıcı silme yetkiniz yok.")
            u=get_object_or_404(User,pk=request.POST.get("user_id"))
            if u==request.user:messages.warning(request,"Kendinizi silemezsiniz.")
            else:u.delete();messages.success(request,"Kullanıcı silindi 🗑️")
            return redirect("user_management")
    return render(request,"user_management.html",{"users":users,"departed_users":departed_users,"profiles":profiles,"hr_profiles":hr_profiles,"GOREVLER":TEAM_CHOICES,"can_unlock_login":request.user.is_superuser or request.user.groups.filter(name="patron").exists()})

@login_required
def employee_detail(request,user_id):
    if not _is_manager(request.user):return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    employee=get_object_or_404(User,pk=user_id);profile,_=EmployeeHRProfile.objects.get_or_create(user=employee);user_profile,_=UserProfile.objects.get_or_create(user=employee);access,_=UserAccess.objects.get_or_create(user=employee)
    if request.method=="POST":
        action=request.POST.get("action","edit_employee").strip()
        if action == "add_annual_leave_opening":
            if not has_full_access(request.user):
                return HttpResponseForbidden("Yalnızca patron veya müdür geçmiş izin kullanımı ekleyebilir.")
            try:
                days = int(request.POST.get("opening_days", ""))
                effective_on = date.fromisoformat(request.POST.get("opening_effective_on", ""))
                if not 1 <= days <= 32767 or effective_on > timezone.localdate():
                    raise ValueError
            except (TypeError, ValueError):
                messages.error(request, "Geçerli bir gün sayısı ve ileri tarih olmayan bir geçiş tarihi girin.")
            else:
                opening, created = AnnualLeaveOpeningUsage.objects.get_or_create(
                    user=employee, defaults={"days": days, "effective_on": effective_on, "created_by": request.user}
                )
                if created:
                    messages.success(request, "Muhasebeden gelen geçmiş yıllık izin kullanımı kaydedildi.")
                elif (opening.days, opening.effective_on) == (days, effective_on):
                    messages.info(request, "Aynı açılış kaydı zaten var; tekrar eklenmedi.")
                else:
                    messages.error(request, "Bu personelin açılış kaydı zaten var; kayıt değiştirilmedi.")
            return redirect("employee_detail", user_id=employee.pk)
        if action == "toggle_system_freeze":
            if not (request.user.is_superuser or request.user.groups.filter(name__in=["patron", "mudur"]).exists()):
                return HttpResponseForbidden("Yalnızca patron veya müdür sistemi dondurabilir.")
            if employee.pk == request.user.pk or employee.is_superuser:
                messages.error(request, "Kendi hesabınız veya sistem yöneticisi hesabı dondurulamaz.")
            else:
                user_profile.system_frozen = not user_profile.system_frozen
                user_profile.save(update_fields=["system_frozen"])
                messages.success(request, "Sistem erişimi donduruldu." if user_profile.system_frozen else "Sistem erişimi yeniden açıldı.")
            return redirect("employee_detail", user_id=employee.pk)
        if action=="update_permissions":
            if not has_feature_access(request.user, "critical.manage_permissions"):
                return HttpResponseForbidden("Kullanıcı yetkilerini değiştirme yetkiniz yok.")
            if employee.groups.filter(name__in=["patron","mudur"]).exists() or employee.is_superuser:
                messages.info(request,"Patron ve müdür rolleri sistemde tam erişimlidir; tek tek yetki kapatılamaz.")
                return redirect("employee_detail",user_id=employee.id)
            explicit = dict(access.feature_permissions or {})
            fallback_values = {}
            for _section, items in FEATURE_GROUPS:
                for feature_key, _label, fallback in items:
                    enabled = request.POST.get(feature_key) == "on"
                    explicit[feature_key] = enabled
                    if fallback:
                        fallback_values[fallback] = fallback_values.get(fallback, False) or enabled
            access.feature_permissions = explicit
            access.data_scope = {
                "orders": request.POST.get("scope_orders", "all") if request.POST.get("scope_orders") in {"all", "active_only"} else "all",
                "customers": request.POST.get("scope_customers", "all") if request.POST.get("scope_customers") in {"all", "active_only"} else "all",
            }
            update_fields = ["feature_permissions", "data_scope", "updated_at"]
            for fallback, enabled in fallback_values.items():
                setattr(access, fallback, enabled)
                update_fields.append(fallback)
            access.save(update_fields=update_fields)
            messages.success(request,f"{employee.get_full_name() or employee.username} yetkileri güncellendi.")
            return redirect("employee_detail",user_id=employee.id)
        if action=="mark_departed":
            if not has_feature_access(request.user, "critical.mark_departed"):
                return HttpResponseForbidden("Kullanıcıyı işten ayrıldı olarak kapatma yetkiniz yok.")
            if employee==request.user:messages.error(request,"Kendi hesabınızı işten ayrılanlara taşıyamazsınız.");return redirect("employee_detail",user_id=employee.id)
            if not profile.employment_end_date:profile.employment_end_date=timezone.localdate();profile.save(update_fields=["employment_end_date","updated_at"])
            employee.is_active=False;employee.save(update_fields=["is_active"]);messages.success(request,f"{employee.get_full_name() or employee.username} işyerinden ayrılanlar listesine taşındı.");return redirect("user_management")
        def parse_date(name):
            raw=request.POST.get(name,"").strip();return date.fromisoformat(raw) if raw else None
        try:
            username=request.POST.get("username","").strip()
            if not username:raise ValueError("Kullanıcı adı boş olamaz.")
            if User.objects.exclude(pk=employee.pk).filter(username__iexact=username).exists():messages.error(request,"Bu kullanıcı adı başka bir kullanıcı tarafından kullanılıyor.");return redirect("employee_detail",user_id=employee.id)
            employee.username=username;employee.first_name=request.POST.get("first_name","").strip();employee.last_name=request.POST.get("last_name","").strip();new_password=request.POST.get("new_password","").strip()
            if new_password:employee.set_password(new_password)
            employee.save();role=request.POST.get("role","personel");role=role if role in {"personel","mudur","patron"} else "personel";employee.groups.clear();group,_=Group.objects.get_or_create(name=role);employee.groups.add(group);gorev=request.POST.get("gorev","yok");valid_gorevler={value for value,_label in TEAM_CHOICES};user_profile.gorev=gorev if gorev in valid_gorevler else "yok";user_profile.save(update_fields=["gorev"])
            profile.phone_number=request.POST.get("phone_number","").strip();profile.national_id=request.POST.get("national_id","").strip();profile.emergency_contact_name=request.POST.get("emergency_contact_name","").strip();profile.emergency_contact_phone=request.POST.get("emergency_contact_phone","").strip();profile.employment_start_date=parse_date("employment_start_date");profile.employment_end_date=parse_date("employment_end_date");profile.sgk_start_date=parse_date("sgk_start_date");profile.birth_date=parse_date("birth_date");profile.annual_leave_carryover=max(0,int(request.POST.get("annual_leave_carryover") or 0));profile.chronic_conditions=request.POST.get("chronic_conditions","").strip();profile.medications=request.POST.get("medications","").strip();profile.note=request.POST.get("note","").strip();profile.save();employee.is_active=not bool(profile.employment_end_date);employee.save(update_fields=["is_active"]);messages.success(request,"Personel bilgileri güncellendi.")
        except (ValueError,TypeError):messages.error(request,"Girilen bilgileri kontrol edin.")
        return redirect("employee_detail",user_id=employee.id)
    access_scope = access.data_scope or {}
    scope_orders = access_scope.get("orders", "all")
    scope_customers = access_scope.get("customers", "all")

    # Personel detayinda tum yetkiler ayni kullanici icin listeleniyor.
    # Grup ve UserAccess bilgisini her yetki satirinda tekrar sorgulamak yerine
    # mevcut access nesnesi ve tek grup sorgusu uzerinden ayni sonucu hesapla.
    employee_has_full_access = employee.is_superuser or employee.groups.filter(name__in=["patron", "mudur"]).exists()
    explicit_permissions = access.feature_permissions or {}
    from app_settings.permission_registry import FEATURES

    def employee_feature_enabled(feature_key):
        if employee_has_full_access:
            return True
        if feature_key in explicit_permissions:
            return bool(explicit_permissions[feature_key])
        fallback = (FEATURES.get(feature_key) or {}).get("fallback")
        if fallback is None:
            return feature_key not in {"orders.invoice_transfer", "planning.edit_calendar"}
        return bool(getattr(access, fallback, False))

    access_sections = [
        SimpleNamespace(
            title=section,
            fields=[
                SimpleNamespace(name=feature_key, label=label, enabled=employee_feature_enabled(feature_key))
                for feature_key, label, _fallback in items
            ],
        )
        for section, items in FEATURE_GROUPS
    ]
    today=timezone.localdate();range_start,range_end,preset=_selected_range(request,today,profile.employment_start_date,profile.employment_end_date);range_records=AttendanceRecord.objects.filter(user=employee,work_date__range=(range_start,range_end));worked_days=range_records.filter(status="worked").count();leave_days=range_records.filter(status="leave").count();sick_days=range_records.filter(status="sick").count();annual_leave_period=range_records.filter(status="annual_leave").count();late_minutes=range_records.aggregate(v=Sum("late_minutes"))["v"] or 0;overtime_minutes=range_records.aggregate(v=Sum("overtime_minutes"))["v"] or 0
    opening_usage = AnnualLeaveOpeningUsage.objects.filter(user=employee).first()
    opening_used_days = opening_usage.days if opening_usage and opening_usage.effective_on <= range_end else 0
    dated_used_days = AttendanceRecord.objects.filter(user=employee,status="annual_leave",work_date__lte=range_end).count()
    used_annual_leave = dated_used_days + opening_used_days
    earned_leave=earned_annual_leave(profile.employment_start_date,range_end,profile.birth_date);total_leave=earned_leave+profile.annual_leave_carryover;remaining_leave=max(0,total_leave-used_annual_leave);service_years,service_months,service_days=_service_parts(profile.employment_start_date,range_end)
    work_events_qs=OrderEvent.objects.select_related("order","order__musteri").filter(user=employee.username,event_type="stage",timestamp__date__range=(range_start,range_end)).exclude(stage__in=FINANCIAL_STAGES).order_by("-timestamp","-id");raw_counts=list(work_events_qs.values("stage","value").annotate(count=Count("id")).order_by("stage","value"));operation_counts=[{"stage":row["stage"],"value":row["value"],"label":_event_label(row["stage"],row["value"]),"count":row["count"]} for row in raw_counts]
    issue_qs=QualityIssue.objects.filter(sorumlu_personeller=employee,created_at__date__range=(range_start,range_end)).select_related("order","order__musteri","kaydeden").distinct().order_by("-created_at","-id");issue_count=issue_qs.count();open_issue_count=issue_qs.filter(durum="ACIK").count()
    if issue_count:operation_counts.append({"stage":"quality_issue","value":"issue","label":"⚠️ Hata Kaydı","count":issue_count})
    activity_items=[]
    for event in work_events_qs:activity_items.append(SimpleNamespace(timestamp=event.timestamp,is_quality=False,source_id=event.pk,operation_label=_event_label(event.stage,event.value,event.aciklama),order=event.order,aciklama=event.aciklama or ""))
    for issue in issue_qs:activity_items.append(SimpleNamespace(timestamp=issue.created_at,is_quality=True,source_id=issue.pk,operation_label=f"⚠️ Hata: {issue.konu} · {'Açık' if issue.durum=='ACIK' else 'Çözüldü'}",order=issue.order,aciklama=issue.aciklama or ""))
    activity_items.sort(key=lambda item:item.timestamp,reverse=True);work_events_total=len(activity_items);work_events_page=Paginator(activity_items,100).get_page(request.GET.get("work_page"));role=employee.groups.first().name if employee.groups.exists() else "personel";role_labels={"personel":"Personel","mudur":"Müdür","patron":"Patron"};team_label=dict(TEAM_CHOICES).get(user_profile.gorev,user_profile.gorev.title())
    work_mode = "orders" if request.GET.get("work_mode") == "orders" else "list"
    work_order_page = (
        Paginator(_group_employee_work(activity_items), 24).get_page(request.GET.get("order_page"))
        if work_mode == "orders" else None
    )
    work_list_query = _employee_work_query(preset, range_start, range_end, "list")
    work_cards_query = _employee_work_query(preset, range_start, range_end, "orders")
    work_panel_requested = "work_mode" in request.GET or "work_page" in request.GET
    return render(request,"teams/employee_detail.html",{"employee":employee,"access":access,"access_sections":access_sections,"scope_orders":scope_orders,"scope_customers":scope_customers,"role_has_full_access":employee_has_full_access,"profile":profile,"today":today,"role":role,"role_label":role_labels.get(role,role.title()),"team_label":team_label,"user_profile":user_profile,"can_toggle_system_freeze": (request.user.is_superuser or request.user.groups.filter(name__in=["patron","mudur"]).exists()) and employee.pk != request.user.pk and not employee.is_superuser,"gorevler":TEAM_CHOICES,"range_start":range_start,"range_end":range_end,"preset":preset,"service_years":service_years,"service_months":service_months,"service_days":service_days,"earned_leave":earned_leave,"opening_usage":opening_usage,"opening_used_days":opening_used_days,"dated_used_days":dated_used_days,"can_add_leave_opening":has_full_access(request.user),"used_annual_leave":used_annual_leave,"total_leave":total_leave,"remaining_leave":remaining_leave,"worked_days":worked_days,"leave_days":leave_days,"sick_days":sick_days,"annual_leave_period":annual_leave_period,"late_minutes":late_minutes,"overtime_minutes":overtime_minutes,"operation_counts":operation_counts,"work_events_total":work_events_total,"work_events_page":work_events_page,"work_order_page":work_order_page,"work_mode":work_mode,"work_list_query":work_list_query,"work_cards_query":work_cards_query,"work_panel_requested":work_panel_requested,"issue_count":issue_count,"open_issue_count":open_issue_count})
