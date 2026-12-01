from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from .instrument_models import NegotiableInstrument


class InstrumentPhotoUploadTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("check-test", "test@example.invalid", "test-password")
        self.client.force_login(self.user)
        self.record = NegotiableInstrument.objects.create(
            kind="CK_CUST", direction="IN", issuer_name="Test",
            amount=100, due_date=date(2026, 12, 31), created_by=self.user,
        )
        self.url = reverse("instrument_attachment_upload", args=[self.record.pk])
        self.detail = reverse("instrument_detail", args=[self.record.pk])
        gate = reverse("instrument_password_gate")
        self.assertEqual(self.client.post(gate, {"password": "test-password"}).status_code, 302)

    def upload(self, file):
        return self.client.post(self.url, {"photo": file}, HTTP_REFERER=f"http://testserver{self.detail}")

    @staticmethod
    def sample(fmt):
        data = BytesIO()
        Image.new("RGB", (128, 64), "white").save(data, format=fmt)
        return data.getvalue()

    @patch("core.instrument_attachment_views.storage")
    def test_heic_stores_valid_jpeg_even_if_client_calls_it_png(self, storage):
        bucket = storage.return_value
        upload = SimpleUploadedFile("photo.png", self.sample("HEIF"), content_type="image/png")
        self.assertRedirects(self.upload(upload), self.detail, fetch_redirect_response=False)
        attachment = self.record.attachments.get()
        path, data = bucket.upload.call_args.args
        self.assertEqual(path, f"instrument-photos/{self.record.pk}/{self.record.pk}-1.jpg")
        self.assertEqual(attachment.storage_path, path)
        self.assertEqual(bucket.upload.call_args.kwargs["file_options"]["content-type"], "image/jpeg")
        with Image.open(BytesIO(data)) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (128, 64)))
            image.verify()
        self.record.refresh_from_db()
        self.assertEqual(self.record.next_photo_sequence, 2)

    @patch("core.instrument_attachment_views.storage")
    def test_png_is_kept_unchanged(self, storage):
        data = self.sample("PNG")
        self.upload(SimpleUploadedFile("a.png", data, content_type="image/png"))
        self.assertEqual(storage.return_value.upload.call_args.args[1], data)
        self.assertTrue(self.record.attachments.get().storage_path.endswith(".png"))

    @patch("core.instrument_attachment_views.storage")
    def test_heif_also_works_on_notes(self, storage):
        self.record.kind = "NT_CUST"
        self.record.save(update_fields=["kind"])
        upload = SimpleUploadedFile("photo.HEIF", self.sample("HEIF"), content_type="image/heif")
        self.upload(upload)
        self.assertTrue(self.record.attachments.get().storage_path.endswith(".jpg"))
        storage.return_value.upload.assert_called_once()

    @patch("core.instrument_attachment_views._MAX_JPEG_EDGE", 64)
    @patch("core.instrument_attachment_views.storage")
    def test_large_dimensions_are_scaled_proportionally(self, storage):
        upload = SimpleUploadedFile("photo.heic", self.sample("HEIF"), content_type="image/heic")
        self.assertRedirects(self.upload(upload), self.detail, fetch_redirect_response=False)
        data = storage.return_value.upload.call_args.args[1]
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.size, (64, 32))

    @patch("core.instrument_attachment_views.storage")
    def test_avif_payload_uses_decoder_and_is_stored_as_jpeg(self, storage):
        upload = SimpleUploadedFile("photo.HEIC", self.sample("AVIF"), content_type="image/heic")
        self.assertRedirects(self.upload(upload), self.detail, fetch_redirect_response=False)
        self.assertTrue(self.record.attachments.get().storage_path.endswith(".jpg"))
        with Image.open(BytesIO(storage.return_value.upload.call_args.args[1])) as image:
            self.assertEqual(image.format, "JPEG")

    @patch("core.instrument_attachment_views.storage")
    def test_ios_mpo_transport_with_jpeg_label_keeps_only_primary_frame(self, storage):
        payload = BytesIO()
        with Image.new("RGB", (128, 64), "red") as primary, Image.new("RGB", (48, 32), "blue") as auxiliary:
            primary.save(payload, format="MPO", save_all=True, append_images=[auxiliary])
        upload = SimpleUploadedFile("IMG_test.jpeg", payload.getvalue(), content_type="image/jpeg")
        self.assertRedirects(self.upload(upload), self.detail, fetch_redirect_response=False)
        self.assertTrue(self.record.attachments.get().storage_path.endswith(".jpg"))
        with Image.open(BytesIO(storage.return_value.upload.call_args.args[1])) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (128, 64)))
            red, green, blue = image.getpixel((0, 0))
            self.assertGreater(red, 240)
            self.assertLess(max(green, blue), 15)
        self.assertEqual(storage.return_value.upload.call_count, 1)

    @patch("core.instrument_attachment_views.storage")
    def test_unsupported_decoded_format_is_logged_and_not_stored(self, storage):
        upload = SimpleUploadedFile("photo.jpg", self.sample("TIFF"), content_type="image/jpeg")
        with self.assertLogs("core.instrument_attachment_views", level="ERROR") as logs:
            self.upload(upload)
        self.assertIn("Desteklenmeyen fotoğraf biçimi: TIFF", "\n".join(logs.output))
        storage.assert_not_called()
        self.assertFalse(self.record.attachments.exists())

    @patch("core.instrument_attachment_views.storage")
    def test_regular_staff_cannot_upload(self, storage):
        staff = get_user_model().objects.create_user("staff-test")
        self.client.force_login(staff)
        upload = SimpleUploadedFile("photo.heic", self.sample("HEIF"), content_type="image/heic")
        self.assertEqual(self.upload(upload).status_code, 403)
        storage.assert_not_called()
        self.assertFalse(self.record.attachments.exists())

    @patch("core.instrument_attachment_views.storage")
    def test_corrupt_heic_never_reaches_storage(self, storage):
        fake = self.sample("HEIF")[:24] + b"x" * 80
        with self.assertLogs("core.instrument_attachment_views", level="ERROR"):
            self.upload(SimpleUploadedFile("bad.heic", fake, content_type="image/heic"))
        storage.assert_not_called()
        self.assertFalse(self.record.attachments.exists())
