from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("product_cards", "0078_folio_receipt_links")]
    operations = [
        migrations.AlterField(
            model_name="material",
            name="kategori",
            field=models.CharField(
                choices=[("KUMAS", "Kumaş"), ("TUL", "Tül"), ("DANTEL", "Dantel"),
                         ("ASTAR", "Astar"), ("TAS", "Taş / Boncuk"),
                         ("FERMUAR", "Aksesuar"), ("DIGER", "Diğer")],
                default="DIGER", max_length=20,
            ),
        ),
    ]
