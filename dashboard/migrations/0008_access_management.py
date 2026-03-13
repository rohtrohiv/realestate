"""
Migration 0008: SSO Access Management Phase 1

Adds:
  - PagePermission   — controllable pages/endpoints
  - AccessRole       — composable roles with M2M to pages
  - UserPropertyMapping — writable counterpart to read-only web_ai.user_roles view
  - UserAccess       — per-user role + page overrides
  - AccessAuditLog   — immutable audit trail for permission changes
"""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0007_add_property_to_income_statement_actual'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # ── PagePermission ───────────────────────────────────────────────
        migrations.CreateModel(
            name='PagePermission',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False)),
                ('slug', models.SlugField(unique=True)),
                ('name', models.CharField(max_length=200)),
                ('url_pattern', models.CharField(max_length=300)),
                ('is_active', models.BooleanField(default=True)),
            ],
            options={'ordering': ['name']},
        ),

        # ── AccessRole ───────────────────────────────────────────────────
        migrations.CreateModel(
            name='AccessRole',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False)),
                ('name', models.CharField(max_length=100, unique=True)),
                ('is_default', models.BooleanField(default=False)),
                ('pages', models.ManyToManyField(blank=True, to='dashboard.PagePermission')),
            ],
            options={'ordering': ['name']},
        ),

        # ── UserPropertyMapping ──────────────────────────────────────────
        migrations.CreateModel(
            name='UserPropertyMapping',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False)),
                ('email', models.CharField(db_index=True, max_length=255)),
                ('entity_id', models.IntegerField()),
                ('property_name', models.CharField(blank=True, default='', max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='property_grants',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={'ordering': ['email', 'entity_id']},
        ),
        migrations.AddConstraint(
            model_name='userpropertymapping',
            constraint=models.UniqueConstraint(
                fields=['email', 'entity_id'],
                name='unique_user_property',
            ),
        ),

        # ── UserAccess ───────────────────────────────────────────────────
        migrations.CreateModel(
            name='UserAccess',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='access_record',
                    to=settings.AUTH_USER_MODEL,
                )),
                ('role', models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='user_accesses',
                    to='dashboard.AccessRole',
                )),
                ('extra_pages', models.ManyToManyField(
                    blank=True,
                    help_text='Individual page grants beyond the assigned role',
                    to='dashboard.PagePermission',
                )),
                ('created_by', models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='access_grants',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={'ordering': ['user__email']},
        ),

        # ── AccessAuditLog ───────────────────────────────────────────────
        migrations.CreateModel(
            name='AccessAuditLog',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False)),
                ('action', models.CharField(max_length=30, choices=[
                    ('role_assign', 'Role Assigned'),
                    ('role_remove', 'Role Removed'),
                    ('page_grant', 'Page Granted'),
                    ('page_revoke', 'Page Revoked'),
                    ('property_add', 'Property Added'),
                    ('property_remove', 'Property Removed'),
                ])),
                ('detail', models.TextField(blank=True, default='')),
                ('timestamp', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='audit_actions',
                    to=settings.AUTH_USER_MODEL,
                )),
                ('target_user', models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='audit_events',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={'ordering': ['-timestamp']},
        ),
    ]
