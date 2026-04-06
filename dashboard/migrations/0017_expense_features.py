import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0016_expense_management'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # --- Expense new fields ---
        migrations.AddField(
            model_name='expense',
            name='gl_code',
            field=models.CharField(blank=True, default='', max_length=50),
        ),
        migrations.AddField(
            model_name='expense',
            name='paid_date',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='expense',
            name='paid_reference',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        # --- ExpenseReport new fields ---
        migrations.AddField(
            model_name='expensereport',
            name='paid_date',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='expensereport',
            name='paid_reference',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        # --- ExpenseTemplate model ---
        migrations.CreateModel(
            name='ExpenseTemplate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100)),
                ('category', models.CharField(max_length=20)),
                ('description', models.TextField(blank=True, default='')),
                ('property_name', models.CharField(blank=True, default='', max_length=255)),
                ('property_number', models.IntegerField(blank=True, null=True)),
                ('gl_code', models.CharField(blank=True, default='', max_length=50)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='expense_templates',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={'db_table': 'expense_template', 'ordering': ['name']},
        ),
    ]
