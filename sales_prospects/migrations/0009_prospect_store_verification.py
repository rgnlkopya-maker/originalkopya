from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sales_prospects", "0008_guided_search_pending_results")]
    operations = [
        migrations.AddField(
            model_name="prospect",
            name="store_verification",
            field=models.JSONField(default=dict, blank=True),
        ),
    ]
