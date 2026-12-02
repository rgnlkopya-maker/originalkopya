from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0108_sewing_rules_start_marker")]

    operations = [
        migrations.AddField(
            model_name="order",
            name="lace_label_printed",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
