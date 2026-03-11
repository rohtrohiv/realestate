"""
Recreate income_statement_summary with property fields.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0005_budgetlineitem_incomestatementactual_and_more'),
    ]

    operations = [
        # Drop and recreate via SQL, update Django state separately
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql='DROP TABLE IF EXISTS income_statement_summary CASCADE;',
                    reverse_sql=migrations.RunSQL.noop,
                ),
            ],
            state_operations=[
                migrations.DeleteModel(name='IncomeStatementSummary'),
            ],
        ),
        migrations.CreateModel(
            name='IncomeStatementSummary',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('property_code', models.CharField(db_index=True, max_length=20)),
                ('property_name', models.CharField(blank=True, default='', max_length=200)),
                ('total_units', models.IntegerField(blank=True, null=True)),
                ('rentable_sqft', models.IntegerField(blank=True, null=True)),
                ('account_name', models.CharField(max_length=200)),
                ('category', models.CharField(max_length=50)),
                ('year', models.SmallIntegerField(db_index=True)),
                ('period_type', models.CharField(choices=[('annual', 'Full Year'), ('ytd', 'Year To Date'), ('prior_ytd', 'Prior Year To Date')], default='annual', max_length=12)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=16)),
                ('period_diff', models.DecimalField(blank=True, decimal_places=2, max_digits=16, null=True)),
                ('period_pct_var', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('as_of_date', models.DateField(blank=True, null=True)),
                ('imported_at', models.DateTimeField(auto_now_add=True)),
                ('import_batch', models.CharField(blank=True, default='', max_length=50)),
            ],
            options={
                'db_table': 'income_statement_summary',
                'unique_together': {('property_code', 'account_name', 'year', 'period_type')},
                'indexes': [
                    models.Index(fields=['property_code'], name='dashboard_in_propert_idx_pc'),
                    models.Index(fields=['year', 'period_type'], name='dashboard_in_year_pe_idx'),
                    models.Index(fields=['category'], name='dashboard_in_categor_idx'),
                ],
            },
        ),
    ]
