from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0011_add_critical_override_fields'),
    ]

    operations = [
        migrations.CreateModel(
            name='BudgetBuilderEntry',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('property_code', models.CharField(max_length=20)),
                ('year', models.IntegerField()),
                ('account_name', models.CharField(max_length=255)),
                ('month', models.IntegerField()),
                ('value', models.IntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('updated_by', models.EmailField(blank=True, default='')),
            ],
            options={
                'db_table': 'budget_builder_entry',
                'ordering': ['property_code', 'year', 'account_name', 'month'],
                'unique_together': {('property_code', 'year', 'account_name', 'month')},
            },
        ),
    ]
