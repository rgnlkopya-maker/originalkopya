from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0107_retail_storage")]

    operations = [
        migrations.AddField(
            model_name="orderevent",
            name="sewing_rules_tracked",
            field=models.BooleanField(editable=False, null=True),
        ),
    ]
