from datetime import date

from django.contrib.auth import get_user_model
from django.template.loader import get_template
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from attendance.models import AttendanceRecord, EmployeeHRProfile

from core.services.annual_leave import earned_annual_leave


class EarnedAnnualLeaveTests(SimpleTestCase):
    def test_service_year_thresholds_are_not_retroactive(self):
        start = date(2010, 3, 2)
        cases = [
            (date(2011, 3, 1), 0), (date(2011, 3, 2), 14),
            (date(2015, 3, 2), 70), (date(2016, 3, 1), 70),
            (date(2016, 3, 2), 90), (date(2020, 3, 2), 170),
            (date(2025, 3, 1), 250), (date(2025, 3, 2), 276),
        ]
        for as_of, days in cases:
            with self.subTest(as_of=as_of):
                self.assertEqual(earned_annual_leave(start, as_of), days)

    def test_age_is_at_each_vesting_and_18_is_included(self):
        self.assertEqual(earned_annual_leave(date(2022, 7, 1), date(2025, 7, 1), date(2005, 7, 2)), 54)
        self.assertEqual(earned_annual_leave(date(2022, 7, 1), date(2025, 7, 1), date(2005, 7, 1)), 48)
        self.assertEqual(earned_annual_leave(date(2022, 7, 1), date(2025, 7, 1), date(1974, 7, 1)), 54)
        self.assertEqual(earned_annual_leave(date(2010, 7, 1), date(2025, 7, 1), date(1950, 7, 1)), 306)

    def test_known_payroll_example(self):
        self.assertEqual(earned_annual_leave(date(2016, 3, 2), date(2026, 11, 30), date(1990, 1, 1)), 170)

    def test_missing_future_and_leap_dates(self):
        self.assertEqual(earned_annual_leave(None, date(2026, 12, 1)), 0)
        self.assertEqual(earned_annual_leave(date(2027, 1, 2), date(2026, 12, 1)), 0)
        self.assertEqual(earned_annual_leave(date(2024, 2, 29), date(2025, 2, 27)), 0)
        self.assertEqual(earned_annual_leave(date(2024, 2, 29), date(2025, 2, 28)), 14)

    def test_employee_detail_template_compiles(self):
        self.assertIsNotNone(get_template("teams/employee_detail.html"))


@override_settings(SECURE_SSL_REDIRECT=False)
class EmployeeLeaveSummaryTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.manager = users.create_superuser("leave-summary-test-manager")
        self.employee = users.create_user("leave-summary-test-employee")
        self.client.force_login(self.manager)
        self.url = reverse("employee_detail", args=[self.employee.pk]) + "?end=2026-11-30"

    def test_new_earned_total_preserves_carryover_and_usage(self):
        profile = EmployeeHRProfile.objects.create(
            user=self.employee, employment_start_date=date(2016, 3, 2),
            annual_leave_carryover=3,
        )
        AttendanceRecord.objects.create(user=self.employee, work_date=date(2026, 11, 23), status="annual_leave")
        response = self.client.get(self.url)
        self.assertEqual(response.context["earned_leave"], 170)
        self.assertEqual(response.context["used_annual_leave"], 1)
        self.assertEqual(response.context["remaining_leave"], 172)
        self.assertContains(response, "yaşa bağlı izin kuralı doğrulanamadı")
        profile.refresh_from_db()
        self.assertEqual(profile.annual_leave_carryover, 3)
        self.assertEqual(AttendanceRecord.objects.filter(user=self.employee, status="annual_leave").count(), 1)

    def test_sgk_is_not_silently_treated_as_employment_start(self):
        EmployeeHRProfile.objects.create(user=self.employee, sgk_start_date=date(2024, 4, 29))
        response = self.client.get(self.url)
        self.assertContains(response, "İşe başlama tarihi eksik; izin hakkı hesaplanamadı.")
        self.assertContains(response, "İtibarıyla Hak Edilen</span><b>—</b>", html=False)
