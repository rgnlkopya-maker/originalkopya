from django.conf import settings
from django.db import models
from django.db.models import F, Q


class RetailDress(models.Model):
    tag = models.CharField(max_length=40, unique=True)
    model = models.CharField(max_length=80)
    size = models.CharField(max_length=20, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["model", "tag"]


class RetailRecord(models.Model):
    dress = models.ForeignKey(RetailDress, null=True, blank=True, on_delete=models.PROTECT)
    customer = models.CharField(max_length=80)
    custom_model = models.CharField(max_length=80, blank=True)
    kind = models.CharField(max_length=4, choices=[("sale", "Satış"), ("rent", "Kiralama")])
    status = models.CharField(max_length=12, default="reserved")
    fitting = models.DateField(null=True, blank=True)
    start = models.DateField()
    end = models.DateField(null=True, blank=True)
    stock_from = models.DateField(null=True, blank=True)
    returned_on = models.DateField(null=True, blank=True)
    ready_on = models.DateField(null=True, blank=True)
    total = models.DecimalField(max_digits=14, decimal_places=2)
    paid = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    deposit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    deposit_refunded = models.BooleanField(default=False)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["start", "pk"]
        constraints = [
            models.CheckConstraint(condition=Q(total__gte=0, paid__gte=0, paid__lte=F("total"), deposit__gte=0), name="retail_valid_amounts"),
            models.CheckConstraint(condition=Q(kind="sale", end__isnull=True) | Q(kind="rent", dress__isnull=False, end__isnull=False, end__gte=F("start")), name="retail_valid_dates"),
        ]


class RetailActivity(models.Model):
    record = models.ForeignKey(RetailRecord, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=24)
    request_key = models.UUIDField(null=True, unique=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class RetailCollection(models.Model):
    """A new retail collection references exactly one shared cash/cari entry."""

    record = models.ForeignKey(RetailRecord, on_delete=models.PROTECT, related_name="cari_collections")
    cash_entry = models.OneToOneField("core.CashEntry", on_delete=models.PROTECT, related_name="retail_collection")
    method = models.CharField(max_length=8, choices=[
        ("CASH", "Nakit"), ("CARD", "Kredi Kartı"), ("TRANSFER", "Havale / EFT"),
    ])
