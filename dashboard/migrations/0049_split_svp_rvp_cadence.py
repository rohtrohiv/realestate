"""Split combined SVP_RVP cadence tier into separate SVP + RVP rules.

The Phase 3 UI shows three distinct columns (RM | RVP | SVP). The role tier
needs separate rules even though Wade's matrix gives them identical numeric
expectations (1x annual standard / 4x annual red).

Source person stays in vw_property_source_of_truth.regional_vp_sr_vp; the
cadence engine resolves to SVP vs RVP based on OllyEmployee.job_title.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0048_site_visit_phase2'),
    ]

    operations = [
        migrations.AlterField(
            model_name='sitevisitcadencerule',
            name='role',
            field=models.CharField(
                choices=[
                    ('President', 'President'),
                    ('SVP', 'Senior VP'),
                    ('RVP', 'Regional VP'),
                    ('RM', 'Regional Manager'),
                    ('BM', 'Business Manager'),
                ],
                max_length=50,
            ),
        ),
        migrations.RunSQL(
            sql=r"""
            SET ROLE web_ai_schema_admins;

            INSERT INTO web_ai.site_visit_cadence_rule
              (role, status, expectation, period_days, expected_count, portfolio_pct, notes, updated_by, updated_at)
            VALUES
              ('SVP','standard','1x Annually',365,1,NULL,NULL,'seed-phase3',NOW()),
              ('SVP','red',     '4x Annually',365,4,NULL,NULL,'seed-phase3',NOW()),
              ('RVP','standard','1x Quarterly',91,1,NULL,'1 visit per quarter (~91 days)','seed-phase3',NOW()),
              ('RVP','red',     'Monthly',     30,1,NULL,'1 visit per month','seed-phase3',NOW())
            ON CONFLICT (role, status) DO NOTHING;

            DELETE FROM web_ai.site_visit_cadence_rule WHERE role='SVP_RVP';

            RESET ROLE;
            """,
            reverse_sql=r"""
            SET ROLE web_ai_schema_admins;

            INSERT INTO web_ai.site_visit_cadence_rule
              (role, status, expectation, period_days, expected_count, portfolio_pct, notes, updated_by, updated_at)
            VALUES
              ('SVP_RVP','standard','1x Annually',365,1,NULL,NULL,'seed',NOW()),
              ('SVP_RVP','red',     '4x Annually',365,4,NULL,NULL,'seed',NOW())
            ON CONFLICT (role, status) DO NOTHING;

            DELETE FROM web_ai.site_visit_cadence_rule WHERE role IN ('SVP','RVP');

            RESET ROLE;
            """,
        ),
    ]
