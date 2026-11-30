import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0104_folio_invoice_shipment_release"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="CashEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("date", models.DateField(db_index=True)),
                ("direction", models.CharField(choices=[("IN", "Giriş"), ("OUT", "Çıkış")], max_length=3)),
                ("currency", models.CharField(choices=[("TRY", "TL"), ("USD", "USD"), ("EUR", "EUR"), ("GBP", "GBP")], default="TRY", max_length=3)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=16)),
                ("description", models.CharField(max_length=200)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("submission_key", models.UUIDField(editable=False, unique=True)),
                ("recorded_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="cash_entries", to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [
                models.CheckConstraint(condition=models.Q(amount__gt=0), name="cash_entry_positive_amount"),
            ]},
        ),
    ]
