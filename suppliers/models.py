from django.conf import settings
from django.db import models


SUPPLIER_CURRENCIES = [("TRY", "TL"), ("USD", "USD"), ("EUR", "EUR"), ("GBP", "GBP")]


class Supplier(models.Model):
    currency = models.CharField("Para birimi", max_length=3, choices=SUPPLIER_CURRENCIES, blank=True, default="")
    ad = models.CharField(max_length=250)
    name_key = models.CharField(max_length=800, unique=True, editable=False)
    aktif = models.BooleanField(default=True, db_index=True)
    resmi_unvan = models.CharField(max_length=250, blank=True, default="")
    vergi_dairesi = models.CharField(max_length=120, blank=True, default="")
    vergi_numarasi = models.CharField(max_length=30, blank=True, default="")
    mersis_no = models.CharField(max_length=40, blank=True, default="")
    ticaret_sicil_no = models.CharField(max_length=50, blank=True, default="")
    posta_kodu = models.CharField(max_length=20, blank=True, default="")
    yetkili_kisi = models.CharField(max_length=150, blank=True, default="")
    telefon = models.CharField(max_length=40, blank=True, default="")
    telefon_2 = models.CharField(max_length=40, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    ulke = models.CharField(max_length=100, blank=True, default="")
    adres = models.TextField(blank=True, default="")
    teslimat_adresi = models.TextField(blank=True, default="")
    fatura_adresi = models.TextField(blank=True, default="")
    dis_ticaret_firmasi = models.CharField(max_length=200, blank=True, default="")
    notlar = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.ad = self.ad.strip()
        self.name_key = self.ad.casefold()
        if kwargs.get("update_fields") is not None and "ad" in kwargs["update_fields"]:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"name_key"}
        super().save(*args, **kwargs)

    def __str__(self):
        return self.ad


class SupplierPurchase(models.Model):
    CURRENCIES = [("TRY", "TL"), ("USD", "USD"), ("EUR", "EUR"), ("GBP", "GBP")]
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchases")
    material = models.ForeignKey("product_cards.Material", on_delete=models.SET_NULL, null=True, related_name="supplier_purchases")
    material_code = models.CharField(max_length=80)
    material_name = models.CharField(max_length=160)
    unit = models.CharField(max_length=10)
    date = models.DateField()
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    unit_price = models.DecimalField(max_digits=14, decimal_places=4)
    currency = models.CharField(max_length=3, choices=CURRENCIES)
    total = models.DecimalField(max_digits=26, decimal_places=2)
    description = models.TextField(blank=True, default="")
    submission_key = models.UUIDField(unique=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["supplier", "-date"], name="supplier_purchase_day_idx")]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="supplier_purchase_qty_positive"),
            models.CheckConstraint(condition=models.Q(unit_price__gt=0), name="supplier_purchase_price_positive"),
            models.CheckConstraint(condition=models.Q(total__gt=0), name="supplier_purchase_total_positive"),
        ]


class PurchaseInvoice(models.Model):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchase_invoices")
    number = models.CharField("Resmî FT No", max_length=80)
    invoice_date = models.DateField("Fatura tarihi")
    due_date = models.DateField("Vade", null=True, blank=True)
    currency = models.CharField(max_length=3, choices=SUPPLIER_CURRENCIES, editable=False)
    subtotal = models.DecimalField(max_digits=24, decimal_places=2, editable=False)
    vat = models.DecimalField(max_digits=24, decimal_places=2, editable=False)
    notes = models.TextField("Not", blank=True, max_length=2000)
    cari_posted = models.BooleanField(default=False, editable=False)
    deleted_at = models.DateTimeField(null=True, blank=True, editable=False)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
                                   on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def total(self):
        return self.subtotal + self.vat

    class Meta:
        ordering = ["-invoice_date", "-pk"]
        constraints = [
            models.UniqueConstraint(
                models.functions.Lower("number"), "supplier",
                condition=models.Q(deleted_at__isnull=True), name="supplier_invoice_number_uq",
            ),
            models.CheckConstraint(
                condition=models.Q(deleted_at__isnull=True) | models.Q(cari_posted=False),
                name="purchase_invoice_deleted_not_posted",
            ),
        ]


class PurchaseInvoiceLine(models.Model):
    invoice = models.ForeignKey(PurchaseInvoice, on_delete=models.CASCADE, related_name="lines")
    material = models.ForeignKey("product_cards.Material", on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="purchase_invoice_lines")
    material_unit = models.CharField(max_length=25, blank=True, default="", editable=False)
    description = models.CharField("Mal / Hizmet", max_length=245)
    quantity = models.DecimalField("Miktar", max_digits=12, decimal_places=3)
    unit_price = models.DecimalField("Birim fiyat", max_digits=12, decimal_places=4)
    vat_rate = models.DecimalField("KDV %", max_digits=5, decimal_places=2)
    net = models.DecimalField(max_digits=24, decimal_places=2, editable=False)
    vat = models.DecimalField(max_digits=24, decimal_places=2, editable=False)

    @property
    def total_with_vat(self):
        return self.net + self.vat

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0, unit_price__gte=0,
                                                       vat_rate__gte=0, vat_rate__lte=100), name="purchase_invoice_line_values"),
        ]


class PurchaseInvoiceCariEvent(models.Model):
    invoice = models.ForeignKey(PurchaseInvoice, on_delete=models.PROTECT, related_name="cari_events")
    action = models.CharField(max_length=7, choices=[("POST", "Cariye Kaydet"), ("UNPOST", "Geri Al")])
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
