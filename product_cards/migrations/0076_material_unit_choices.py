from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("product_cards", "0075_manual_list_price")]

    operations = [
        migrations.AlterField(
            model_name="material",
            name="birim",
            field=models.CharField(
                max_length=10,
                choices=[("M", "Metre"), ("ADET", "Adet"), ("KG", "Kilogram"), ("GR", "Gram"),
                         ("DIZI", "Dizi"), ("DESTE", "Deste"), ("TOP", "Top"), ("BAG", "Bağ"), ("PAKET", "Paket")],
                default="M",
            ),
        ),
    ]
