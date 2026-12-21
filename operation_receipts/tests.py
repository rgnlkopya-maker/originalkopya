from uuid import uuid4

from django.contrib.auth import get_user_model
from django.http import HttpResponseRedirect, JsonResponse
from django.test import RequestFactory, TestCase

from core.operation_guard import json_ok, replay_operation
from .models import OperationReceipt


class OperationReceiptTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("operation-test")
        self.factory = RequestFactory()

    def request(self, key, *, path="/example/1", body=None, user=None):
        request = self.factory.post(path, body or {}, HTTP_X_OPERATION_ID=str(key))
        request.user = user or self.user
        return request

    def test_same_submission_replays_but_equal_data_with_new_key_is_allowed(self):
        writes = []

        @replay_operation("test", success=json_ok)
        def save(request):
            writes.append(request.POST["model"])
            return JsonResponse({"ok": True, "id": len(writes)})

        key = uuid4()
        first = save(self.request(key, body={"model": "1012"}))
        retry = save(self.request(key, body={"model": "1012"}))
        separate = save(self.request(uuid4(), body={"model": "1012"}))
        self.assertEqual(first.content, retry.content)
        self.assertEqual(retry["X-Operation-Replayed"], "1")
        self.assertNotEqual(separate.content, first.content)
        self.assertEqual(writes, ["1012", "1012"])

    def test_failed_validation_can_retry_and_replay_is_scoped(self):
        @replay_operation("test", success=lambda response: response.status_code == 302)
        def save(request):
            if not request.POST.get("valid"):
                return JsonResponse({"ok": False}, status=400)
            return HttpResponseRedirect("/saved/")

        key = uuid4()
        self.assertEqual(save(self.request(key)).status_code, 400)
        self.assertFalse(OperationReceipt.objects.exists())
        self.assertEqual(save(self.request(key, body={"valid": "1"}))["Location"], "/saved/")
        self.assertEqual(save(self.request(key, path="/example/2")).status_code, 400)
        other = get_user_model().objects.create_user("operation-other")
        self.assertEqual(save(self.request(key, user=other)).status_code, 400)
