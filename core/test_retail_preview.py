from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from core.retail_preview import retail_preview


@override_settings(SECURE_SSL_REDIRECT=False)
class RetailPreviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.manager = users.create_user("retail-manager")
        cls.manager.groups.add(Group.objects.create(name="mudur"))
        cls.worker = users.create_user("retail-worker")

    def test_manager_has_menu_and_local_demo_only(self):
        url = reverse("retail_preview")
        self.client.force_login(self.manager)
        response = self.client.get(url)
        self.assertContains(response, '<a href="/perakende/"', count=1)
        for label in ("Deneme ekranı", "Satışlar", "Kiralamalar", "Takvim"):
            self.assertContains(response, label)
        self.assertNotContains(response, "chatgpt.site")
        self.assertEqual(self.client.post(url, {"customer": "Örnek"}).status_code, 405)

    def test_login_and_role_required(self):
        url = reverse("retail_preview")
        self.assertEqual(Client().get(url).status_code, 302)
        request = RequestFactory().get(url)
        request.user = self.worker
        with self.assertRaises(PermissionDenied):
            retail_preview(request)
