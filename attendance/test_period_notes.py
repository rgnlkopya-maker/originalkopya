from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import AttendancePeriodNote, AttendanceRecord


@override_settings(SECURE_SSL_REDIRECT=False)
class AttendancePeriodNoteTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_superuser("manager", password="test-password")
        self.worker = User.objects.create_user("worker")
        self.other = User.objects.create_user("other")
        self.dashboard = reverse("attendance_dashboard")
        self.endpoint = reverse("attendance_save_period_note")
        self.client.force_login(self.manager)
        self.client.get(self.dashboard + "?view=annual&year=2026")
        gate = self.client.post(reverse("attendance_password_gate"), {"password": "test-password"})
        self.assertEqual(gate.status_code, 302)

    def submit(self, **overrides):
        return self.client.post(self.endpoint, {
            "user_id": self.worker.pk, "period_start": "2026-01-06",
            "note": "Rapor bildirildi\nİzin bekliyor\nFazla mesai kontrol", "color": "yellow",
            **overrides,
        })

    def test_saves_in_exact_person_and_pay_period_cell_without_affecting_attendance(self):
        AttendanceRecord.objects.create(user=self.worker, work_date=date(2026, 1, 8), status="sick")
        self.assertEqual(self.submit().status_code, 200)
        entry = AttendancePeriodNote.objects.get()
        self.assertEqual((entry.user, entry.period_start, entry.updated_by, entry.color),
                         (self.worker, date(2026, 1, 6), self.manager, "yellow"))
        response = self.client.get(self.dashboard + "?view=annual&year=2026")
        jan, feb = response.context["annual_rows"][:2]
        jan_cells = {cell["user"].pk: cell for cell in jan["cells"]}
        feb_cells = {cell["user"].pk: cell for cell in feb["cells"]}
        self.assertEqual(jan_cells[self.worker.pk]["period_note"], entry)
        self.assertIsNone(jan_cells[self.other.pk]["period_note"])
        self.assertIsNone(feb_cells[self.worker.pk]["period_note"])
        self.assertContains(response, "Rapor bildirildi")
        self.assertContains(response, 'data-note-color="yellow"')
        self.assertNotContains(self.client.get(self.dashboard + "?view=monthly&year=2026&month=1"), "Rapor bildirildi")
        self.assertEqual(AttendanceRecord.objects.get().status, "sick")

    def test_color_and_note_independent_and_can_be_cleared(self):
        self.assertEqual(self.submit(note="", color="blue").status_code, 200)
        self.assertEqual(AttendancePeriodNote.objects.get().color, "blue")
        self.assertEqual(self.submit(note="Not", color="").status_code, 200)
        self.assertEqual(AttendancePeriodNote.objects.get().note, "Not")
        self.assertEqual(AttendancePeriodNote.objects.get().color, "")
        self.assertEqual(self.submit(note="", color="").status_code, 200)
        self.assertEqual(AttendancePeriodNote.objects.get().note, "")

    def test_rejects_extra_lines_invalid_color_wrong_day_and_hidden_person(self):
        self.assertEqual(self.submit(note="1\n2\n3\n4").status_code, 400)
        self.assertEqual(self.submit(color="unknown").status_code, 400)
        self.assertEqual(self.submit(period_start="2026-01-01").status_code, 400)
        self.other.is_active = False
        self.other.save(update_fields=["is_active"])
        self.assertEqual(self.submit(user_id=self.other.pk).status_code, 404)
        self.assertFalse(AttendancePeriodNote.objects.exists())

    def test_requires_attendance_password_gate(self):
        self.client.logout()
        self.client.force_login(self.manager)
        self.assertEqual(self.submit().status_code, 403)
        self.assertFalse(AttendancePeriodNote.objects.exists())

    def test_staff_member_cannot_write(self):
        self.client.logout()
        self.client.force_login(self.worker)
        self.assertEqual(self.submit().status_code, 403)
        self.assertFalse(AttendancePeriodNote.objects.exists())
