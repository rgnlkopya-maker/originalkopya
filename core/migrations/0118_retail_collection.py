import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0117_cari_instrument_links'),
    ]

    operations = [
        migrations.CreateModel(
            name='RetailCollection',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('method', models.CharField(choices=[('CASH', 'Nakit'), ('CARD', 'Kredi Kartı'), ('TRANSFER', 'Havale / EFT')], max_length=8)),
                ('cash_entry', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='retail_collection', to='core.cashentry')),
                ('record', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='cari_collections', to='core.retailrecord')),
            ],
        ),
    ]
