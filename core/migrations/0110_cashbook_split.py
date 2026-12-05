from django.db import migrations, models


CASHBOOKS = [("TOTAL", "Toplam Kasa"), ("RETAIL", "Perakende Kasası"), ("WHOLESALE", "Toptan Kasası")]


class Migration(migrations.Migration):
    dependencies = [("core", "0109_order_lace_label_printed")]

    operations = [
        migrations.AddField(
            model_name="cashentry", name="cashbook",
            field=models.CharField(max_length=9, choices=CASHBOOKS, default="TOTAL", db_index=True),
        ),
        migrations.AddField(
            model_name="cashopeningbalance", name="cashbook",
            field=models.CharField(max_length=9, choices=CASHBOOKS, default="TOTAL"),
        ),
        migrations.AlterField(
            model_name="cashopeningbalance", name="currency",
            field=models.CharField(max_length=3, choices=[("TRY", "TL"), ("USD", "USD"), ("EUR", "EUR"), ("GBP", "GBP")]),
        ),
        migrations.AddConstraint(
            model_name="cashopeningbalance",
            constraint=models.UniqueConstraint(fields=["cashbook", "currency"], name="cash_opening_cashbook_currency"),
        ),
    ]
