from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from .templatetags.holiday_tags import moli_yilbasi_susu


class HolidayThemeTests(TestCase):
    def test_uses_local_dates_and_expires_on_january_second(self):
        for day, display in [
            (date(2026, 12, 2), False),
            (date(2026, 12, 3), True),
            (date(2027, 1, 1), True),
            (date(2027, 1, 2), False),
            (date(2027, 12, 3), False),
        ]:
            with self.subTest(day=day), patch("app_settings.templatetags.holiday_tags.timezone.localdate", return_value=day):
                self.assertEqual(moli_yilbasi_susu(), display)

    def test_authenticated_navbar_has_one_separate_row_and_login_has_none(self):
        marker = 'class="moli-holiday-row no-print"'
        manager = get_user_model().objects.create_user("holiday-preview-manager")
        manager.groups.add(Group.objects.get_or_create(name="mudur")[0])
        with patch("app_settings.templatetags.holiday_tags.moli_yilbasi_susu", return_value=True):
            self.assertNotContains(self.client.get(reverse("login")), marker)
        self.client.force_login(manager)
        for day, expected in [(date(2026,12,3), True), (date(2027,1,2), False)]:
            with self.subTest(day=day), patch("app_settings.templatetags.holiday_tags.timezone.localdate", return_value=day):
                page = self.client.get(reverse("order_list"))
                if expected:
                    self.assertContains(page, marker, count=1)
                    self.assertIn(b'</nav>', page.content.split(marker.encode(), 1)[0])
                else:
                    self.assertNotContains(page, marker)
