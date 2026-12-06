from django.db import models


class BusinessChange(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.CharField(max_length=160)
    preview_actor = models.CharField(max_length=160, blank=True, default="")
    category = models.CharField(max_length=40)
    record_ref = models.CharField(max_length=200, db_index=True)
    record_label = models.CharField(max_length=220)
    action = models.CharField(max_length=8, choices=[
        ("added", "Eklendi"), ("edited", "Değiştirildi"), ("deleted", "Silindi"),
    ])
    fields = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
