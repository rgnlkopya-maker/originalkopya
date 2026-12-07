import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0111_business_change")]

    operations = [
        migrations.CreateModel(
            name="ShippingBox",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.CharField(blank=True, default="", max_length=32)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("closed_at", models.DateTimeField(blank=True, null=True)),
            ],
        ),
        migrations.CreateModel(
            name="ShippingBoxItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("packed_at", models.DateTimeField(auto_now=True)),
                ("box", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="items", to="core.shippingbox")),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="shipping_box_item", to="core.order")),
            ],
        ),
    ]
