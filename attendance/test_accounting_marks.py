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
        self.assertEqual(self.mark(self.leave, "deducted").status_code, 302)
        self.assertEqual(self.mark(self.leave, "deducted").status_code, 302)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 409)
        self.assertEqual(self.mark(self.leave, "reported", "deducted").status_code, 409)
        self.assertEqual(self.mark(self.leave, "pending", "deducted").status_code, 302)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 302)
        self.assertEqual(AttendanceAccountingMark.objects.get(record=self.leave).decision, "reported")
        self.assertEqual(AttendanceAccountingMark.objects.count(), 1)
        self.assertEqual(LogEntry.objects.filter(change_message__contains="attendance_accounting_mark").count(), 3)
        self.assertEqual(list(AttendanceRecord.objects.order_by("id").values()), before)

    def test_filters_and_pay_period_include_only_eligible_attendance(self):
        self.assertContains(self.client.get(self.dashboard), "Muhasebe İşaretleri")
        self.assertEqual(self.mark(self.absent, "reported").status_code, 400)
        self.assertEqual(self.mark(self.future, "deducted").status_code, 400)
        self.assertEqual(self.mark(self.late, "deducted").status_code, 302)
        result = self.mark(self.absent, "deducted", accounting_filter="deducted")
        self.assertIn("year=2026&month=11&accounting=deducted", result.url)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 302)
        for filter_, expected in [("deducted", {self.late.pk, self.absent.pk}), ("reported", {self.leave.pk}), ("pending", set())]:
            result = self.client.get(self.dashboard + "&accounting=" + filter_)
            self.assertEqual({row["record"].pk for row in result.context["accounting_rows"]}, expected)

    def test_role_and_password_are_enforced(self):
        self.client.force_login(self.employee)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.mark(self.leave, "reported").status_code, 403)
        self.assertFalse(AttendanceAccountingMark.objects.exists())

    def test_changed_attendance_does_not_display_old_mark_as_current(self):
        self.assertEqual(self.mark(self.leave, "reported").status_code, 302)
        AttendanceRecord.objects.filter(pk=self.leave.pk).update(status="absent")
        self.assertEqual(self.mark(self.leave, "deducted").status_code, 409)
        response = self.client.get(self.dashboard + "&accounting=pending")
        self.assertIn(self.leave.pk, {row["record"].pk for row in response.context["accounting_rows"]})
