from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0043_ollyreminder'),
    ]

    operations = [
        migrations.CreateModel(
            name='PropertyMarketSubmarket',
            fields=[
                ('asset_name', models.CharField(max_length=128, primary_key=True, serialize=False)),
                ('market', models.CharField(blank=True, max_length=200, null=True)),
                ('submarket', models.CharField(blank=True, max_length=200, null=True)),
                ('imported_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'db_table': 'property_market_submarket',
                'ordering': ['asset_name'],
            },
        ),
    ]
