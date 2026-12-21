from django.conf import settings
from django.db import models


class WorkplaceSettings(models.Model):
    name = models.CharField(max_length=120, default="Moli Tekstil")
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    second_location_name = models.CharField(max_length=120, default="Gaziemir", blank=True)
    second_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    second_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    normal_radius_m = models.PositiveIntegerField(default=50)
    overtime_radius_m = models.PositiveIntegerField(default=100)
    work_start = models.TimeField(default="08:30")
    work_end = models.TimeField(default="19:00")
    late_tolerance_minutes = models.PositiveIntegerField(default=5)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "İşyeri puantaj ayarı"
        verbose_name_plural = "İşyeri puantaj ayarları"

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def location_ready(self):
        return self.latitude is not None and self.longitude is not None

    @property
    def second_location_ready(self):
        return self.second_latitude is not None and self.second_longitude is not None

    def active_locations(self):
        locations = []
        if self.location_ready:
            locations.append(("Çankaya", self.latitude, self.longitude))
        if self.second_location_ready:
            locations.append((self.second_location_name or "Gaziemir", self.second_latitude, self.second_longitude))
        return locations

    def __str__(self):
        return self.name


class EmployeeHRProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="hr_profile",
    )
    phone_number = models.CharField(max_length=30, blank=True, default="")
    national_id = models.CharField(max_length=11, blank=True, default="")
    emergency_contact_name = models.CharField(max_length=120, blank=True, default="")
    emergency_contact_phone = models.CharField(max_length=30, blank=True, default="")
    employment_start_date = models.DateField(null=True, blank=True)
    employment_end_date = models.DateField(null=True, blank=True)
    sgk_start_date = models.DateField(null=True, blank=True)
    birth_date = models.DateField(null=True, blank=True)
    annual_leave_carryover = models.PositiveIntegerField(default=0)
    chronic_conditions = models.TextField(blank=True, default="")
    medications = models.TextField(blank=True, default="")
    note = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user} özlük profili"


class AnnualLeaveOpeningUsage(models.Model):
    """One accounting baseline; not a calendar attendance record."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    days = models.PositiveSmallIntegerField()
    effective_on = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(days__gt=0), name="annual_leave_opening_days_positive"),
        ]


class AttendanceDevice(models.Model):
    STATUS_CHOICES = [
        ("pending", "Onay Bekliyor"),
        ("approved", "Onaylı"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="attendance_device",
    )
    token_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", db_index=True)
    user_agent = models.CharField(max_length=500, blank=True, default="")
    registered_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_attendance_devices",
    )

    def __str__(self):
        return f"{self.user} - {self.get_status_display()}"


class AttendanceRecord(models.Model):
    STATUS_CHOICES = [
        ("worked", "Çalıştı"),
        ("leave", "İzinli"),
        ("annual_leave", "Yıllık İzin"),
        ("sick", "Raporlu"),
        ("other", "Diğer"),
        ("absent", "Gelmedi"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="attendance_records")
    work_date = models.DateField(db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="worked")
    note = models.TextField(blank=True, default="")
    report_image_url = models.URLField(blank=True, default="")
    check_in = models.DateTimeField(null=True, blank=True)
    check_out = models.DateTimeField(null=True, blank=True)
    check_in_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_in_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_out_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_out_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_in_distance_m = models.PositiveIntegerField(null=True, blank=True)
    check_out_distance_m = models.PositiveIntegerField(null=True, blank=True)
    late_minutes = models.PositiveIntegerField(default=0)
    early_leave_minutes = models.PositiveIntegerField(default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    checkout_forgotten = models.BooleanField(default=False, db_index=True)
    checkout_forgotten_resolved_at = models.DateTimeField(null=True, blank=True)
    checkout_forgotten_resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_forgotten_checkouts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-work_date", "user__username"]
        constraints = [
            models.UniqueConstraint(fields=["user", "work_date"], name="unique_user_attendance_day")
        ]
        indexes = [models.Index(fields=["work_date", "user"])]

    @property
    def is_complete(self):
        return bool(self.check_in and self.check_out)

    @property
    def work_minutes(self):
        if not self.check_in or not self.check_out:
            return 0
        return max(0, int((self.check_out - self.check_in).total_seconds() // 60))

    def __str__(self):
        return f"{self.user} - {self.work_date}"


class AttendanceAbsenceRun(models.Model):
    work_date = models.DateField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SalaryProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="salary_profile")
    monthly_net = models.DecimalField(max_digits=13, decimal_places=2, default=0)
    visible_in_salary = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)


class SalaryPeriod(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_periods")
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    base_net = models.DecimalField(max_digits=13, decimal_places=2)
    adjustment = models.DecimalField(max_digits=13, decimal_places=2, default=0)
    deduction = models.DecimalField(max_digits=13, decimal_places=2, default=0)
    locked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "year", "month"], name="unique_salary_period")]

    @property
    def earned(self):
        return self.base_net + self.adjustment - self.deduction

    @property
    def total_paid(self):
        return sum((t.amount for t in self.transactions.filter(voided_at__isnull=True)), 0)

    @property
    def remaining(self):
        return self.earned - self.total_paid


class SalaryTransaction(models.Model):
    METHOD_CHOICES = [("cash", "Nakit"), ("bank", "Banka"), ("other", "Diğer")]
    KIND_CHOICES = [("payment", "Maaş Ödemesi"), ("advance", "Avans")]
    period = models.ForeignKey(SalaryPeriod, on_delete=models.PROTECT, related_name="transactions")
    amount = models.DecimalField(max_digits=13, decimal_places=2)
    paid_on = models.DateField()
    method = models.CharField(max_length=12, choices=METHOD_CHOICES, default="cash")
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default="payment")
    note = models.CharField(max_length=300, blank=True, default="")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_payments_recorded")
    created_at = models.DateTimeField(auto_now_add=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="salary_payments_voided")


class SalaryRate(models.Model):
    """Effective-dated net salary; historical periods remain independent snapshots."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_rates")
    monthly_net = models.DecimalField(max_digits=13, decimal_places=2)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_salary_rates")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["user", "start_date"], name="unique_salary_rate_start")
        ]


class SalaryPaymentPlan(models.Model):
    """Future cash planning only; never affects earned or paid balances."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_payment_plans")
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    planned_on = models.DateField()
    amount = models.DecimalField(max_digits=13, decimal_places=2)
    kind = models.CharField(max_length=12, choices=[("advance", "Avans"), ("payment", "Maaş Ödemesi")], default="advance")
    method = models.CharField(max_length=12, choices=[("cash", "Elden"), ("bank", "Bankadan")], default="cash")
    note = models.CharField(max_length=300, blank=True, default="")
    completed = models.BooleanField(default=False)
    payment = models.OneToOneField("SalaryTransaction", on_delete=models.PROTECT, null=True, blank=True, related_name="payment_plan")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_salary_payment_plans")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["planned_on", "id"]


class AttendanceAccountingMark(models.Model):
    class Decision(models.TextChoices):
        PENDING = "pending", "Bekliyor"
        DEDUCTED = "deducted", "Maaştan kesildi"
        REPORTED = "reported", "Muhasebeye yıllık izin bildirildi"

    record = models.OneToOneField(AttendanceRecord, on_delete=models.CASCADE, related_name="accounting_mark")
    decision = models.CharField(max_length=12, choices=Decision.choices)
    attendance_status = models.CharField(max_length=20, choices=AttendanceRecord.STATUS_CHOICES)
    marked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    marked_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(decision__in=["pending", "deducted", "reported"]),
                name="attendance_accounting_valid_decision",
            ),
            models.CheckConstraint(
                condition=~models.Q(decision="reported") | models.Q(attendance_status="annual_leave"),
                name="attendance_accounting_report_only_annual",
            ),
        ]


class AttendancePeriodNote(models.Model):
    class Color(models.TextChoices):
        NONE = "", "Renksiz"
        YELLOW = "yellow", "Sarı"
        GREEN = "green", "Yeşil"
        BLUE = "blue", "Mavi"
        PINK = "pink", "Pembe"
        PURPLE = "purple", "Mor"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    period_start = models.DateField()
    note = models.TextField(blank=True, max_length=180)
    color = models.CharField(max_length=8, choices=Color.choices, blank=True, default="")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "period_start"], name="attendance_note_unique_user_period")]
