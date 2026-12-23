from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.conf import settings
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from core.models import UrunKod, GalleryAlbum, URUN_TIPI_CHOICES, Order

@override_settings(SECURE_SSL_REDIRECT=False, MIDDLEWARE=[m for m in settings.MIDDLEWARE if m != "app_settings.middleware.MoliAccessMiddleware"])
class GalleryProductPlusTests(TestCase):
    def setUp(self):
        self.manager = get_user_model().objects.create_user("gallery-plus-manager", password="test")
        self.manager.groups.add(Group.objects.get_or_create(name="mudur")[0])
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.manager)

    def test_shared_modal_and_create_from_gallery(self):
        listing = self.client.get(reverse("product_gallery"))
        self.assertContains(listing, 'data-bs-target="#urunKodModal"')
        self.assertContains(listing, 'id="urunKodModal" data-gallery-return="')
        self.assertContains(listing, 'function urunKodKaydet()')
        self.assertContains(listing, reverse("urun_kod_ekle_ajax"))
        self.assertIn("csrftoken", self.client.cookies)
        url = reverse("urun_kod_ekle_ajax")
        self.assertEqual(self.client.post(url, {"kod": "QCPLUS42", "urun_tipi": URUN_TIPI_CHOICES[0][0]}).status_code,403)
        data = {"kod": "QCPLUS42", "urun_tipi": URUN_TIPI_CHOICES[0][0]}
        headers = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}
        self.assertTrue(self.client.post(url,data,**headers).json()["success"])
        self.assertTrue(GalleryAlbum.objects.filter(code="QCPLUS42").exists())
        self.assertEqual(Order.objects.count(),0)
        self.assertContains(self.client.get(reverse("product_gallery")+"?q=QCPLUS42"),"QCPLUS42")
        order_form = self.client.get(reverse("order_multi_create"))
        self.assertContains(order_form,"QCPLUS42")
        self.assertContains(order_form,'data-bs-target="#urunKodModal"')
        self.assertContains(order_form,'function urunKodKaydet()')
        self.assertNotContains(order_form,'data-gallery-return=')
        self.assertFalse(self.client.post(url,data,**headers).json()["success"])
        self.assertEqual(UrunKod.objects.filter(kod="QCPLUS42").count(),1)
        pk = UrunKod.objects.get(kod="QCPLUS42").pk
        self.assertTrue(self.client.post(reverse("urun_kod_pasif_yap_ajax"),{"id":pk},**headers).json()["success"])
        self.assertFalse(UrunKod.objects.get(pk=pk).aktif)
        self.assertTrue(GalleryAlbum.objects.filter(code="QCPLUS42").exists())
    
    def test_staff_and_detail_dont_show_management_button(self):
        staff = get_user_model().objects.create_user("gallery-staff-test")
        self.client.force_login(staff)
        self.assertNotContains(self.client.get(reverse("product_gallery")), 'id="urunKodModal"')
        self.client.force_login(self.manager)
        album=GalleryAlbum.objects.create(code="QADetail")
        self.assertNotContains(self.client.get(reverse("product_gallery")+f"?album={album.pk}"), 'id="urunKodModal"')
