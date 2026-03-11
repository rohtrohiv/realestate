"""
Recreate income_statement_actual with property fields.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0006_add_property_to_income_statement_summary'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql='DROP TABLE IF EXISTS income_statement_actual CASCADE;',
                    reverse_sql=migrations.RunSQL.noop,
                ),
            ],
            state_operations=[
                migrations.DeleteModel(name='IncomeStatementActual'),
            ],
        ),
        migrations.CreateModel(
            name='IncomeStatementActual',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('property_code', models.CharField(db_index=True, max_length=20)),
                ('property_name', models.CharField(blank=True, default='', max_length=200)),
                ('total_units', models.IntegerField(blank=True, null=True)),
                ('rentable_sqft', models.IntegerField(blank=True, null=True)),
                ('year', models.SmallIntegerField(db_index=True)),
                ('month', models.SmallIntegerField()),
                ('is_mtd', models.BooleanField(default=False)),
                ('account_code', models.CharField(max_length=30)),
                ('account_name', models.CharField(max_length=200)),
                ('category', models.CharField(max_length=50)),
                ('subcategory', models.CharField(max_length=100)),
                ('is_summary_line', models.BooleanField(default=False)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=16)),
                ('as_of_date', models.DateField(blank=True, null=True)),
                ('imported_at', models.DateTimeField(auto_now_add=True)),
                ('import_batch', models.CharField(blank=True, default='', max_length=50)),
            ],
            options={
                'db_table': 'income_statement_actual',
                'unique_together': {('property_code', 'year', 'month', 'account_code', 'is_mtd')},
                'indexes': [
                    models.Index(fields=['property_code'], name='dashboard_isa_prop_idx'),
                    models.Index(fields=['year', 'month'], name='dashboard_isa_ym_idx'),
                    models.Index(fields=['category'], name='dashboard_isa_cat_idx'),
                    models.Index(fields=['account_code'], name='dashboard_isa_acct_idx'),
                ],
            },
        ),
    ]
