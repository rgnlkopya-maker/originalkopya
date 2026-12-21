from django.conf import settings
from django.db import models


class OperationReceipt(models.Model):
    """The outcome of one explicitly identified form submission."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    scope = models.CharField(max_length=250)
    operation_id = models.UUIDField()
    status = models.PositiveSmallIntegerField(default=0)
    destination = models.TextField(blank=True)
    payload = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("actor", "scope", "operation_id"),
                name="operation_receipt_actor_scope_id_unique",
            ),
        ]
