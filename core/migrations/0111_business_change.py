from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0110_cashbook_split")]
    operations = [
        migrations.CreateModel(
            name="BusinessChange",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("actor", models.CharField(max_length=160)),
                ("preview_actor", models.CharField(blank=True, default="", max_length=160)),
                ("category", models.CharField(max_length=40)),
                ("record_ref", models.CharField(db_index=True, max_length=200)),
                ("record_label", models.CharField(max_length=220)),
                ("action", models.CharField(choices=[("added", "Eklendi"), ("edited", "Değiştirildi"), ("deleted", "Silindi")], max_length=8)),
                ("fields", models.JSONField(blank=True, default=list)),
            ],
            options={"ordering": ("-created_at", "-id")},
        ),
    ]
