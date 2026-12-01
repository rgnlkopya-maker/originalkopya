from datetime import date
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from attendance.models import AttendanceAccountingMark, AttendanceRecord


@override_settings(SECURE_SSL_REDIRECT=False)
class AttendanceAccountingMarkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.manager = users.create_user("attendance-mark-manager", password="local-test-pass")
        cls.manager.groups.add(Group.objects.get_or_create(name="mudur")[0])
        cls.employee = users.create_user("attendance-mark-employee", password="local-test-pass")
        cls.leave = AttendanceRecord.objects.create(user=cls.employee, work_date=date(2026, 11, 25), status="annual_leave")
        cls.absent = AttendanceRecord.objects.create(user=cls.employee, work_date=date(2026, 12, 1), status="absent")
        cls.late = AttendanceRecord.objects.create(user=cls.employee, work_date=date(2026, 11, 26), status="worked", late_minutes=20)
        cls.future = AttendanceRecord.objects.create(user=cls.employee, work_date=date(2026, 12, 2), status="annual_leave")

    def setUp(self):
        self.clock = patch("attendance.views.timezone.localdate", return_value=date(2026, 12, 1))
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.client.force_login(self.manager)
        self.client.post(reverse("attendance_password_gate"), {"password": "local-test-pass"})
        self.url = reverse("attendance_mark_accounting")
        self.dashboard = reverse("attendance_dashboard") + "?view=monthly&year=2026&month=11"

    def mark(self, record, decision, expected="pending", **kwargs):
        return self.client.post(self.url, {
            "record_id": record.pk, "attendance_status": record.status,
            "decision": decision, "expected_decision": expected, **kwargs,
        })

    def test_mutually_exclusive_marks_and_undo_do_not_modify_attendance(self):
        before = list(AttendanceRecord.objects.order_by("id").values())
        self.assertEqual(self.mark(self.leave, "deducted").status_code, 200)
        self.assertEqual(self.mark(self.leave, "deducted").status_code, 200)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 409)
        self.assertEqual(self.mark(self.leave, "reported", "deducted").status_code, 409)
        self.assertEqual(self.mark(self.leave, "pending", "deducted").status_code, 200)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 200)
        self.assertEqual(AttendanceAccountingMark.objects.get(record=self.leave).decision, "reported")
        self.assertEqual(AttendanceAccountingMark.objects.count(), 1)
        self.assertEqual(LogEntry.objects.filter(change_message__contains="attendance_accounting_mark").count(), 3)
        self.assertEqual(list(AttendanceRecord.objects.order_by("id").values()), before)

    def calendar_marks(self, response):
        return {
            cell["record"].pk: cell["accounting"]
            for row in response.context["matrix_rows"] for cell in row["cells"] if cell["record"]
        }

    def test_marks_render_on_calendar_cells_and_not_in_a_separate_table(self):
        response = self.client.get(self.dashboard)
        self.assertContains(response, 'id="editAccounting"')
        self.assertContains(response, f'data-accounting-record="{self.leave.pk}" data-accounting="pending"')
        self.assertNotContains(response, 'id="muhasebe-isaretleri"')
        self.assertNotContains(response, "Geçmiş Kullanımı Olanların Yıllık İzin Bakiyesi")
        self.assertEqual(self.mark(self.absent, "reported").status_code, 400)
        self.assertEqual(self.mark(self.future, "deducted").status_code, 400)
        self.assertEqual(self.mark(self.late, "deducted").json()["decision"], "deducted")
        self.assertEqual(self.mark(self.absent, "deducted").json()["decision"], "deducted")
        self.assertEqual(self.mark(self.leave, "reported").json()["decision"], "reported")
        response = self.client.get(self.dashboard)
        self.assertEqual(self.calendar_marks(response), {
            self.late.pk: "deducted", self.absent.pk: "deducted",
            self.leave.pk: "reported", self.future.pk: None,
        })
        self.assertContains(response, f'data-accounting-record="{self.leave.pk}" data-accounting="reported"')

    def test_role_and_password_are_enforced(self):
        self.client.force_login(self.employee)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 403)
        self.assertFalse(AttendanceAccountingMark.objects.exists())

    def test_changed_attendance_does_not_display_old_mark_as_current(self):
        self.assertEqual(self.mark(self.leave, "reported").status_code, 200)
        AttendanceRecord.objects.filter(pk=self.leave.pk).update(status="absent")
        self.assertEqual(self.mark(self.leave, "deducted").status_code, 409)
        response = self.client.get(self.dashboard)
        self.assertEqual(self.calendar_marks(response)[self.leave.pk], "pending")

    def test_excluded_people_remain_opt_in_for_dated_leave(self):
        departed = get_user_model().objects.create_user("former-employee", is_active=False)
        leave = AttendanceRecord.objects.create(user=departed, work_date=date(2026, 11, 9), status="annual_leave")
        ordinary = AttendanceRecord.objects.create(user=departed, work_date=date(2026, 11, 10), status="worked")
        normal = self.client.get(self.dashboard)
        self.assertNotIn(leave.pk, self.calendar_marks(normal))
        self.assertContains(normal, "Diğer izin kayıtlarını göster")
        expanded = self.client.get(self.dashboard + "&extra_leave=1")
        self.assertNotIn(departed, expanded.context["users"])
        self.assertIn(departed, expanded.context["calendar_users"])
        self.assertEqual(self.calendar_marks(expanded)[leave.pk], "pending")
        self.assertNotIn(ordinary.pk, self.calendar_marks(expanded))
        self.assertEqual(self.mark(leave, "reported").status_code, 200)
