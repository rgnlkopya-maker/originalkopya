from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("product_cards", "0074_folio_invoice_shipment_release")]

    operations = [
        migrations.CreateModel(
            name="ManualListPrice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("try_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ("usd_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ("eur_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ("product", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="manual_list_price", to="core.urunkod")),
            ],
        ),
    ]
