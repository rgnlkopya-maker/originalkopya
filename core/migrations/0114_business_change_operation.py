from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0113_workshop_duration_alert")]
    operations = [
        migrations.AddField(
            model_name="businesschange", name="operation_id",
            field=models.UUIDField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="businesschange", name="target_model",
            field=models.CharField(blank=True, default="", max_length=40, null=True),
        ),
        migrations.AddField(
            model_name="businesschange", name="target_id",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
    ]
