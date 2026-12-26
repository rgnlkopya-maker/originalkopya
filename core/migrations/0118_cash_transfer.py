import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0117_cari_instrument_links"),
    ]
    operations = [
        migrations.CreateModel(
            name="CashTransfer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("submission_key", models.UUIDField(editable=False, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("destination_entry", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="cash_transfer_in", to="core.cashentry")),
                ("source_entry", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="cash_transfer_out", to="core.cashentry")),
            ],
            options={"constraints": [models.CheckConstraint(condition=~models.Q(source_entry=models.F("destination_entry")), name="cash_transfer_distinct_entries")]},
        ),
    ]
