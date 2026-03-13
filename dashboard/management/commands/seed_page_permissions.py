"""
Management command: seed_page_permissions

Creates PagePermission records from the dashboard URL patterns and creates
the three initial AccessRoles matching the current Azure AD groups.

Usage:
    python manage.py seed_page_permissions
    python manage.py seed_page_permissions --reset-roles
"""
from django.core.management.base import BaseCommand
from django.utils.text import slugify


# All pages in the dashboard with human-readable names
PAGE_DEFINITIONS = [
    ('dashboard',               'Dashboard',                      '/'),
    ('overview',                'Overview',                       '/overview/'),
    ('financial-reporting',     'Financial Reporting',            '/financial-reporting/'),
    ('demographics',            'Demographics',                   '/demographics/'),
    ('card-transactions',       'Card Transactions',              '/card-transactions/'),
    ('acquisitions',            'Acquisitions Dashboard',         '/acquisitions/'),
    ('investor',                'Investor Dashboard',             '/investor/'),
    ('market-rent',             'Market Rent',                    '/market-rent/'),
    ('critical-incidents',      'Critical Incidents',             '/critical-incidents/'),
    ('data-verification',       'Data Verification',              '/verification/'),
    ('drillthrough-units',      'Drillthrough: Units',            '/drillthrough/units/'),
    ('drillthrough-occupancy',  'Drillthrough: Occupancy',        '/drillthrough/occupancy/'),
    ('drillthrough-exposure',   'Drillthrough: Exposure',         '/drillthrough/exposure/'),
    ('drillthrough-delinquency','Drillthrough: Delinquency',      '/drillthrough/delinquency/'),
    ('drillthrough-service-req','Drillthrough: Service Requests', '/drillthrough/service-request/'),
    ('drillthrough-avg-turn',   'Drillthrough: Avg Turn Time',    '/drillthrough/avg-turn-time/'),
    ('drillthrough-trade-out',  'Drillthrough: Trade Out',        '/drillthrough/trade-out/'),
    ('drillthrough-renewal',    'Drillthrough: Renewal Tracking', '/drillthrough/renewal-tracking/'),
    ('drillthrough-vacancy-cost','Drillthrough: Vacancy Cost',    '/drillthrough/vacancy-cost/'),
    ('ai-chat',                 'AI Chat',                        '/ai-chat/'),
    ('ai-report-pdf',           'AI Report PDF',                  '/ai-report-pdf/'),
    ('analytics',               'Advanced Analytics',             '/analytics/'),
    ('dev-access',              'Developer Access Management',    '/dev/access/'),
]

# Initial roles and which page slugs they include
ROLE_DEFINITIONS = [
    {
        'name': 'Corporate',
        'is_default': False,
        'pages': '__all__',   # all pages
    },
    {
        'name': 'Regional Manager',
        'is_default': False,
        'pages': '__all__',   # same as Corporate — all pages
    },
    {
        'name': 'Business Manager',
        'is_default': True,
        'pages': [            # dashboard-only access per the proposal
            'dashboard', 'overview', 'demographics',
            'drillthrough-units', 'drillthrough-occupancy', 'drillthrough-exposure',
            'drillthrough-delinquency', 'drillthrough-service-req',
            'drillthrough-avg-turn', 'drillthrough-trade-out',
            'drillthrough-renewal', 'drillthrough-vacancy-cost',
            'ai-chat',
        ],
    },
]


class Command(BaseCommand):
    help = 'Seed PagePermission records and initial AccessRoles from URL patterns.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--reset-roles',
            action='store_true',
            help='Delete existing AccessRole records before re-seeding.',
        )

    def handle(self, *args, **options):
        from dashboard.models import PagePermission, AccessRole

        # ── Seed PagePermissions ────────────────────────────────────────
        created_pages = 0
        for slug, name, url in PAGE_DEFINITIONS:
            _, created = PagePermission.objects.update_or_create(
                slug=slug,
                defaults={'name': name, 'url_pattern': url, 'is_active': True},
            )
            if created:
                created_pages += 1

        self.stdout.write(
            self.style.SUCCESS(
                f'PagePermissions: {created_pages} created, '
                f'{len(PAGE_DEFINITIONS) - created_pages} already existed.'
            )
        )

        # ── Optionally reset roles ──────────────────────────────────────
        if options['reset_roles']:
            AccessRole.objects.all().delete()
            self.stdout.write(self.style.WARNING('Existing AccessRoles deleted.'))

        # ── Seed AccessRoles ────────────────────────────────────────────
        all_pages = list(PagePermission.objects.all())
        created_roles = 0
        for role_def in ROLE_DEFINITIONS:
            role, created = AccessRole.objects.get_or_create(
                name=role_def['name'],
                defaults={'is_default': role_def.get('is_default', False)},
            )
            if role_def['pages'] == '__all__':
                role.pages.set(all_pages)
            else:
                pages = PagePermission.objects.filter(slug__in=role_def['pages'])
                role.pages.set(pages)
            role.save()
            if created:
                created_roles += 1

        self.stdout.write(
            self.style.SUCCESS(
                f'AccessRoles: {created_roles} created, '
                f'{len(ROLE_DEFINITIONS) - created_roles} already existed.'
            )
        )
        self.stdout.write(
            self.style.SUCCESS(
                'Done. Visit /dev/access/ to manage user roles and property assignments.'
            )
        )
