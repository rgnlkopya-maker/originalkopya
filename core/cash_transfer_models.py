"""A virman owns two immutable cash entries; neither can be reversed alone."""
from django.db import models


class CashTransfer(models.Model):
    submission_key = models.UUIDField(unique=True, editable=False)
    source_entry = models.OneToOneField(
        "core.CashEntry", on_delete=models.PROTECT, related_name="cash_transfer_out",
    )
    destination_entry = models.OneToOneField(
        "core.CashEntry", on_delete=models.PROTECT, related_name="cash_transfer_in",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(source_entry=models.F("destination_entry")),
                name="cash_transfer_distinct_entries",
            ),
        ]
