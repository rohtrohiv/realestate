# -*- coding: utf-8 -*-
"""Render the DB diagrams as plain SVG images + a single HTML page (no tools needed).

Output:
  docs/db-diagrams/img/<NN>_<name>.svg   one image per diagram
  docs/db-diagrams/diagrams.html         all 12 diagrams in one scrollable web page

Just double-click diagrams.html (opens in any browser) or click an .svg in VS Code.
Mirrors the layout/classification of build_db_drawio.py.
"""
import os
import re
import psycopg2
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'docs', 'db-diagrams')
IMG = os.path.join(OUT, 'img')
os.makedirs(IMG, exist_ok=True)


def env(k):
    for line in open(os.path.join(ROOT, '.env'), encoding='utf-8'):
        if line.strip().startswith(k + '='):
            return line.split('=', 1)[1].strip()


conn = psycopg2.connect(host=env('DB_HOST'), port=env('DB_PORT'), dbname=env('DB_NAME'),
                        user=env('DB_USER'), password=env('DB_PASSWORD'), connect_timeout=15)
cur = conn.cursor()
cur.execute("""
SELECT n.nspname, c.relname,
  CASE c.relkind WHEN 'r' THEN 'table' WHEN 'v' THEN 'view' WHEN 'm' THEN 'matview' ELSE c.relkind::text END,
  COALESCE(s.n_live_tup,0)
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
LEFT JOIN pg_stat_user_tables s ON s.relid=c.oid
WHERE n.nspname IN ('analytics','web_ai') AND c.relkind IN ('r','v','m','p','f') ORDER BY 1,2;""")
rels = cur.fetchall()
cur.execute("""SELECT table_schema,table_name,column_name FROM information_schema.columns
WHERE table_schema IN ('analytics','web_ai') ORDER BY 1,2,ordinal_position;""")
cols = defaultdict(list)
for s, t, c in cur.fetchall():
    cols[(s, t)].append(c)
cur.execute("""
SELECT tc.table_schema,tc.table_name,kcu.column_name,ccu.table_schema,ccu.table_name,ccu.column_name
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu ON tc.constraint_name=kcu.constraint_name AND tc.table_schema=kcu.table_schema
JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name=tc.constraint_name AND ccu.table_schema=tc.table_schema
WHERE tc.constraint_type='FOREIGN KEY' AND tc.table_schema IN ('analytics','web_ai') ORDER BY 1,2;""")
fks = cur.fetchall()
conn.close()

JUNK = re.compile(r'(_bkp|_bak|_sav|_savepoint|_old$|_test$|_test_|^test_|_check$|_cdc$|_16_01|_03_19'
                  r'|_24_03|_27_02|_5_06|_12_may|_20260316|sav_2025|sav_2026|_2025_\d|_2026_\d'
                  r'|_not_used|^temp_|^testtable|_history_fiscal_end|_new$)', re.I)
DIAG_NAME = {0: 'Lineage & Rollups', 1: 'Conformed Dimensions', 2: 'Finance & GL', 3: 'Leasing & Renewals',
             4: 'Occupancy & Availability', 5: 'Maintenance & Turns', 6: 'Collections & Delinquency',
             7: 'Marketing & Leads', 8: 'Resident & Demographics', 9: 'Auth, RBAC & Access',
             10: 'Expense Management', 11: 'Olly, Daily Focus, Site Visits & Ops'}

# one-line "what is this diagram showing" blurbs, keyed by the page short name
SUMMARIES = {
    'Big Picture': "The 30,000-foot view. The core things Olympus tracks — Property, Unit, Lease, Resident — "
                   "and the business areas built on top of them. Read each arrow as a sentence "
                   "(e.g. “a Property has many Units”).",
    'Dim Build Flow': "How the main dimension tables get built, left to right: each raw source "
                      "report is loaded into a staging table, combined and cleaned in temporary tables, then "
                      "merged into the final dim. dim_info_property is built from 3 sources (entities, "
                      "acquisitions, RevenueManagement property info); dim_unit from the unit / rent-roll "
                      "exports; dim_unit_amenties_hist from the unit-amenities export; and "
                      "dim_income_budget_category from the income-statement and budget feeds. Dashed lines "
                      "show cross-dim lookups (e.g. amenities resolving its onsite ID and unit key from "
                      "dim_info_property and dim_unit).",
    'Fact Build Flow': "How the main fact tables get built, in the same left-to-right shape as the "
                       "dimensions: each raw source report loads into a staging table, gets cleaned and "
                       "merged in temporary tables, then written to the final fact. One fact per business "
                       "area is shown. Availability (fact_availability_history) combines three unit / "
                       "rent-roll exports and appends only rows that changed vs each unit's latest "
                       "snapshot. Finance builds fact_income_statement and fact_budget_statement from the "
                       "income-statement and budget feeds, resolving property and GL category. Lease, "
                       "Lease Expiration / Renewal, Turnover and Delinquency each clean a single source "
                       "export and resolve the unit key from dim_unit before loading. Dashed lines are the "
                       "cross-dim lookups; the merge label notes how each fact is written (upsert, "
                       "append-only deltas, snapshot diff, or a dated daily snapshot).",
    'Master Map': "The whole database on one page. The shared tables that everything joins to sit in the "
                  "center; each business area is a cluster around them. The spokes show every area connects "
                  "through the same handful of shared keys — that's what makes it one connected database. "
                  "Hover any box to spotlight its connections, or use the search box to find a table.",
    'Data Flow': "How raw data becomes dashboard-ready. Each row is one pipeline reading left-to-right: "
                 "raw source table → cleaned “BI” version → the serving copy the app reads → "
                 "page-specific “drill-through”. This is why the same name can appear more than once.",
    'Shared Tables': "The shared reference tables almost everything else links to — Property, Unit, Resident, "
                     "GL account, Calendar. Think of these as the core “nouns” the whole warehouse hangs off of.",
    'Finance & GL': "The money tables: income statements, budgets, balance sheet, card spend, management fees and "
                    "loans. Each one rolls up to a Property and a GL account, by month.",
    'Leasing & Renewals': "Everything about leases: new signings, trade-outs (rent change from one lease to the next), "
                          "renewals and expirations, concessions, and market rents — mostly tracked at the Unit and Lease level.",
    'Occupancy & Availability': "Who's in and who's out: unit availability, occupancy, exposure (upcoming vacancy), and "
                                "the trend snapshots that feed the occupancy charts.",
    'Maintenance & Turns': "Work on the physical units: resident service requests, make-ready turns between residents, "
                           "rehab and CapEx costs, and unit amenities.",
    'Collections & Delinquency': "Money owed: delinquency balances and history by property and unit, plus the "
                                 "loop-tie collections feed.",
    'Marketing & Leads': "Top-of-funnel and reputation: Knock and Ellis lead activity, Elise AI leasing, SOCi and "
                         "Google reviews, and RealPage activity — tracked per property over time.",
    'Resident & Demographics': "Who the residents are: contact-level detail and demographic summaries (age, income, "
                               "employment) linked to units and residents.",
    'Auth, RBAC & Access': "Who can log in and what they can see. The User table is the hub; groups, roles, page "
                           "permissions and property mappings control access. These use real database links (foreign keys).",
    'Expense Management': "The internal expense app: expense reports and line items with attachments, categories, GL "
                          "accounts, approvals and trips. Real foreign keys throughout, all tying back to a User.",
    'Olly, Daily Focus, Site Visits & Ops': "The operational apps inside the dashboard: Olly AI assistant chats, Daily "
                                            "Focus meeting submissions, site visits, critical incidents and contractor tracking.",
}

APP = {}
for t in ['auth_user', 'auth_group', 'auth_group_permissions', 'auth_permission', 'auth_user_groups',
          'auth_user_user_permissions', 'django_admin_log', 'django_content_type', 'django_session',
          'django_migrations', 'django_cache', 'dashboard_accessrole', 'dashboard_accessrole_pages',
          'dashboard_pagepermission', 'dashboard_useraccess', 'dashboard_useraccess_extra_pages',
          'dashboard_accessauditlog', 'dashboard_userpropertymapping', 'group_access_policy',
          'azure_group_cache', 'access_change_log', 'user_access_override', 'user_activity_log',
          'impersonation_log', 'user_roles', 'olly_access_tier', 'sms_phone_registry']:
    APP[t] = 9
for t in ['expense', 'expense_report', 'expense_action_token', 'expense_alloc_template',
          'expense_approval_settings', 'expense_attachment', 'expense_audit_log', 'expense_category',
          'expense_comment', 'expense_custom_field', 'expense_custom_field_value', 'expense_delegation',
          'expense_export_mapping', 'expense_gl_account', 'expense_template', 'expense_trip',
          'expense_user_role', 'unassigned_receipt']:
    APP[t] = 10
for t in ['olly_conversation', 'olly_message', 'olly_bot_conversation', 'olly_employee',
          'olly_knowledge', 'olly_monitor_job', 'olly_reminder', 'olly_user_profile',
          'daily_focus_meeting', 'daily_focus_submission', 'daily_focus_attachment',
          'site_visit', 'site_visit_day', 'site_visit_alias', 'site_visit_alias_audit',
          'site_visit_cadence_audit', 'site_visit_cadence_rule', 'site_visit_red_list',
          'site_visit_red_list_audit', 'site_visit_sync_state', 'site_visit_unmatched',
          'critical_incident', 'ops_property_audit', 'monitored_contractor',
          'contractor_presence_snapshot', 'property_file_audit', 'property_file_audit_latest',
          'mypipeline_pipelineapprovalevent', 'mypipeline_pipelinedraft', 'mypipeline_pipelineitemorder',
          'acquisition_pipeline', 'disposition_pipeline']:
    APP[t] = 11

DIMS = {'dim_info_property', 'dim_unit', 'dim_contact_level_details', 'dim_resident_demographics',
        'dim_income_budget_category', 'dim_card_transaction', 'dim_real_estate_owned_managed_property_stage',
        'dim_unit_amenties_hist', 'dimdate', 'property_master', 'property_market_submarket',
        'vw_property_source_of_truth', 'vw_property_timeline', 'revenue_management_property_info',
        'real_estate_owned_managed_properties_loan_details', 'dim_move_out_reason_category',
        'vw_bi_dim_info_property', 'vw_bi_dim_unit', 'vw_bi_dim_unit_amenities_hist', 'vw_bi_dim_requests',
        'vw_bi_dim_income_budget_categories', 'property_map_ids', 'dim_requests', 'dim_requests_new'}

DOMAIN_KW = [
    ('Finance/GL', 2, ['income_statement', 'budget', 'card_', 'card_drill', 'finance_drill', 'finance_kpi',
                       'comparative_balance', 'management_fee', 'rental_income', 'forecast', 'loan',
                       'banner', 'revenue', 'recap', 'finincial', 'financial']),
    ('Leasing & Renewals', 3, ['lease', 'tradeout', 'trade_out', 'renewal', 'renewel', 'expiration',
                               'concession', 'market_rent', 'market_rate', 'move_out', 'moveout']),
    ('Occupancy & Availability', 4, ['availab', 'availb', 'occupancy', 'exposure', 'trend_analysis',
                                     'unit_trend', 'lease_trend', 'unit_level']),
    ('Maintenance & Turns', 5, ['request', 'turn', 'rehab', 'capx', 'turnover', 'amenit']),
    ('Collections/Delinquency', 6, ['delinqu', 'loop_tie']),
    ('Marketing & Leads', 7, ['knock', 'ellis', 'elise', 'google_review', 'soci', 'property_visit',
                              'activity_report', 'rent_grata', 'loyal']),
    ('Resident & Demographics', 8, ['demographic', 'contact_level', 'resident', 'jobs_summary']),
    ('Reporting Rollups/Other', 0, ['weekly_report', 'weekly_stats', 'monday', 'digest', 'livcor_weekly',
                                    'kpi_export', 'dq_', 'etl_', 'sync_state', 'pipeline_execution',
                                    'trend_chart_cache', 'temp_dim']),
]


def classify(t):
    if t in APP:
        return APP[t]
    if t in DIMS:
        return 1
    n = t.lower()
    for _name, dg, kws in DOMAIN_KW:
        if any(k in n for k in kws):
            return dg
    return 0


def grain(clist):
    cl = [c.lower() for c in clist]
    def H(*ts):
        return any(any(t in c for c in cl) for t in ts)
    g = []
    if H('property_number', 'property_code', 'onsiteid', 'onesiteid', 'property_id', 'property_name',
         'entity_id', 'yardi_id'):
        g.append('Prop')
    if H('site_id_property_unit_number', 'unit_number', 'unit_code'):
        g.append('Unit')
    if H('resident_member_id', 'resident_id', 'household', 'tenant'):
        g.append('Res')
    if H('lease_id', 'leaseid', 'lease_number', 'scheduledleaseend', 'lease_start', 'lease_end'):
        g.append('Lease')
    if H('account_code', 'chart_of_accounts', 'gl_account', 'category_id', 'category_code'):
        g.append('GL')
    if H('snapshot', 'insert_date', 'date_key', 'transaction_date', 'as_of', 'fiscal') or 'month' in cl:
        g.append('Date')
    return g


CONFORMED = [
    ('PROP', 'dim_info_property', '(Property)', ['property_number', 'property_code', 'onsiteid', 'onesiteid',
                                                'property_name', 'entity_id', 'yardi_id']),
    ('UNIT', 'dim_unit', '(Unit)', ['site_id_property_unit_number', 'unit_number']),
    ('RES', 'resident dim', '(Resident)', ['resident_member_id', 'resident_id', 'household_name']),
    ('GL', 'dim_income_budget_category', '(GL)', ['account_code', 'chart_of_accounts', 'category_code',
                                                  'category_id', 'gl_account']),
    ('DATE', 'dimdate', '(Date)', ['snapshot_date', 'date_key', 'transaction_date', 'fiscal_month']),
]


def fact_edges(s, t):
    cl = [c.lower() for c in cols[(s, t)]]
    out = []
    for tag, _l, _s2, toks in CONFORMED:
        hit = next((c for c in cl for tk in toks if tk in c), None)
        if hit:
            out.append((tag, hit))
    return out


def base(t):
    b = t.lower()
    b = re.sub(r'^(vw_bi_|vw_|olympus_)', '', b)
    b = re.sub(r'(_snapshot|_v2|_updated.*|_base|_parent_.*|_sub_.*|_card_base|_drill_through.*'
               r'|_hist|_history|_month_end|_monthly|_weekly|_quarterly|_yearly)$', '', b)
    b = re.sub(r'^(fact_|dim_)', '', b)
    return b


live = [(s, t, k, r) for (s, t, k, r) in rels if not JUNK.search(t)]
by_diag = defaultdict(list)
for s, t, k, r in live:
    by_diag[classify(t)].append((s, t, k, r))

# which grains each business area carries — drives cross-domain bridges + the Master Map
GRAIN_EDGE = {'PROP': 'by Property', 'UNIT': 'by Unit', 'RES': 'by Resident', 'GL': 'by GL account'}
GRAIN_DIM = {'Prop': 'PROP', 'Unit': 'UNIT', 'Lease': 'UNIT', 'Res': 'RES', 'GL': 'GL'}
domain_grains = {}
for _dg, _tbls in by_diag.items():
    gs = set()
    for s, t, k, r in _tbls:
        gs.update(grain(cols[(s, t)]))
    domain_grains[_dg] = gs

# colors by kind: (fill, stroke)
COLOR = {'fact': ('#dae8fc', '#6c8ebf'), 'dim': ('#d5e8d4', '#82b366'), 'app': ('#ffe6cc', '#d79b00'),
         'hub': ('#f8cecc', '#b85450'), 'ext': ('#f0f0f0', '#aaaaaa'),
         'raw': ('#e1d5e7', '#9673a6'), 'bi': ('#d5e8d4', '#82b366'), 'serve': ('#dae8fc', '#6c8ebf'),
         'drill': ('#ffe6cc', '#d79b00'),
         'core': ('#1C2C4A', '#1C2C4A'), 'topic': ('#e3f7fc', '#1C2C4A'),
         'bridge': ('#ece3fb', '#8a63c9'),
         # dim-build pipeline stages
         'src': ('#ede4fa', '#9673a6'), 'stg': ('#e6f4e4', '#5a9e5a'),
         'tmp': ('#ffeccc', '#d79b00'), 'final': ('#1C2C4A', '#1C2C4A'),
         # fact-build pipeline: the final fact table (navy) vs the dims it joins (lighter slate-navy)
         'factf': ('#1C2C4A', '#1C2C4A'), 'dimref': ('#48648E', '#48648E')}
# per-kind text colors: (title, tech subtitle, link line)
TEXT = {'core': ('#ffffff', '#cdd9ea', '#9fe9f5'), 'final': ('#ffffff', '#cdd9ea', '#9fe9f5'),
        'factf': ('#ffffff', '#cdd9ea', '#9fe9f5'), 'dimref': ('#ffffff', '#dde6f3', '#9fe9f5')}
TEXT_DEFAULT = ('#1C2C4A', '#7a7a7a', '#2a8aa0')
# friendly label per box color, for the in-diagram legend
KIND_LABEL = {'core': 'Core business concept', 'topic': 'Business area', 'dim': 'Shared reference table',
              'fact': 'Data table', 'app': 'App / system table', 'hub': 'Key record',
              'ext': 'External (other page)', 'raw': 'Raw source', 'bi': 'Cleaned (BI) layer',
              'serve': 'App serving copy', 'drill': 'Drill-through (page) layer',
              'bridge': 'Connects to another area',
              'src': 'Raw source report', 'stg': 'Staging table',
              'tmp': 'Temp table (clean & merge)', 'final': 'Final dim table',
              'factf': 'Final fact table', 'dimref': 'Shared dim table'}

GRAIN_WORDS = {'Prop': 'Property', 'Unit': 'Unit', 'Res': 'Resident', 'Lease': 'Lease',
               'GL': 'GL', 'Date': 'Month'}
ACRONYMS = {'kpi': 'KPI', 'kpis': 'KPIs', 'gl': 'GL', 'ai': 'AI', 'rbac': 'RBAC', 'sms': 'SMS',
            'reo': 'REO', 'soci': 'SOCi', 'bi': 'BI', 'dq': 'DQ', 'etl': 'ETL', 'capx': 'CapEx'}
# curated plain-English names for the tables business users will actually look for
OVERRIDES = {
    'dim_info_property': 'Property', 'dim_unit': 'Unit', 'dim_contact_level_details': 'Resident (Contact Details)',
    'dim_resident_demographics': 'Resident Demographics', 'dim_income_budget_category': 'GL Account Category',
    'dim_card_transaction': 'Card Transaction', 'dim_real_estate_owned_managed_property_stage': 'Property Ownership (REO)',
    'dim_requests': 'Service Requests', 'dim_unit_amenties_hist': 'Unit Amenities', 'dimdate': 'Calendar / Date',
    'fact_income_statement': 'Income Statement (Actual)', 'fact_budget_statement': 'Budget',
    'fact_lease': 'Lease', 'fact_lease_report': 'Lease Report', 'fact_lease_trade_out_report': 'Lease Trade-Out',
    'fact_lease_expiration_renewal': 'Lease Expiration & Renewal', 'fact_unit_renewel_offer_analysis': 'Renewal Offer Analysis',
    'fact_delinquent_history': 'Delinquency History', 'fact_availability_history': 'Availability History',
    'fact_turnover_history': 'Unit Turnover', 'fact_lease_activity_detail': 'Lease Activity',
    'fact_lease_all_units': 'Lease (All Units)', 'fact_unit_type_market_rates': 'Market Rents by Unit Type',
    'auth_user': 'User', 'auth_group': 'Group', 'expense_report': 'Expense Report', 'expense': 'Expense',
    'olly_conversation': 'Olly Conversation', 'olly_message': 'Olly Message', 'olly_employee': 'Employee Directory',
    'site_visit': 'Site Visit', 'critical_incident': 'Critical Incident', 'daily_focus_meeting': 'Daily Focus Meeting',
    'daily_focus_submission': 'Daily Focus Submission', 'group_access_policy': 'Page Access Policy',
    'dashboard_userpropertymapping': 'User to Property Map', 'comparative_balance_sheet': 'Balance Sheet',
    'management_fee_collected': 'Management Fees', 'demographics': 'Resident Demographics',
    'service_request_drill_through': 'Service Requests (detail)', 'delinquency_drill_through_v2': 'Delinquency (detail)',
}
PERSON_FK = {'user_id', 'created_by_id', 'submitted_by_id', 'reviewed_by_id', 'actor_id', 'target_user_id',
             'uploaded_by_id', 'author_id', 'impersonator_id', 'target_id', 'delegate_id', 'delegator_id',
             'approver_override_id', 'granted_by_id', 'updated_by_id', 'source_user_id'}
FK_PHRASE = {'report_id': 'on report', 'expense_id': 'on expense', 'conversation_id': 'in conversation',
             'meeting_id': 'for meeting', 'submission_id': 'for submission', 'field_id': 'for field',
             'group_id': 'in group', 'role_id': 'with role', 'permission_id': 'grants permission',
             'content_type_id': 'of type', 'trip_id': 'on trip', 'category_id': 'in category',
             'gl_account_id': 'to GL account', 'default_gl_account_id': 'default GL account',
             'visit_id': 'for visit', 'contractor_id': 'for contractor', 'useraccess_id': 'for access grant',
             'accessrole_id': 'for role', 'pagepermission_id': 'for page', 'migrated_to_id': 'migrated to',
             'source_conversation_id': 'from conversation'}


def friendly_title(name):
    if not name:
        return name
    raw = name.split('.')[-1]
    if raw in OVERRIDES:
        return OVERRIDES[raw]
    if ' ' in raw:                # already a friendly label (e.g. a conceptual node)
        return raw
    s = re.sub(r'^(vw_bi_|vw_|olympus_|dim_|fact_)', '', raw).replace('_', ' ').strip()
    words = [ACRONYMS.get(w.lower(), w[:1].upper() + w[1:]) for w in s.split()]
    return ' '.join(words) or raw


def friendly_edge(label):
    if not label or ' ' in label:
        return label
    l = label.lower()
    if 'site_id_property_unit_number' in l or 'unit_number' in l or l in ('unit', 'unit_code'):
        return 'by Unit'
    if any(p in l for p in ['property_number', 'property_code', 'onsiteid', 'onesiteid', 'property_name',
                            'property_id', 'entity_id', 'yardi_id']):
        return 'by Property'
    if 'resident' in l or 'household' in l:
        return 'by Resident'
    if any(p in l for p in ['account', 'category', 'chart_of_accounts', 'gl_account']):
        return 'by GL account'
    if any(p in l for p in ['snapshot', 'date', 'month', 'fiscal']):
        return 'by Month'
    if l in PERSON_FK:
        return 'by user'
    if l in FK_PHRASE:
        return FK_PHRASE[l]
    return (l[:-3] if l.endswith('_id') else l).replace('_', ' ')


def grain_words(s, t):
    return [GRAIN_WORDS[g] for g in grain(cols[(s, t)]) if g in GRAIN_WORDS]


def node_for(s, t, k, nid, x, y, w, h, kind):
    return {'id': nid, 'title': friendly_title(t), 'tech': f"{s}.{t}",
            'links': grain_words(s, t), 'x': x, 'y': y, 'w': w, 'h': h, 'kind': kind}


# ---------- page models ----------
def warehouse_model(dg):
    facts = sorted(by_diag.get(dg, []))
    used = set()
    for s, t, k, r in facts:
        for tag, _ in fact_edges(s, t):
            used.add(tag)
    nodes, edges, dim_id = [], [], {}
    cx, dy = 560, 60
    for tag, lab, sublab, _ in CONFORMED:
        if tag not in used:
            continue
        nid = f"dim_{tag}"
        dim_id[tag] = nid
        nodes.append({'id': nid, 'title': sublab.strip('() '), 'tech': lab, 'links': [],
                      'x': cx, 'y': dy, 'w': 240, 'h': 60, 'kind': 'dim'})
        dy += 120
    ly = ry = 40
    for i, (s, t, k, r) in enumerate(facts):
        nid = f"f{i}"
        if i % 2 == 0:
            x, y = 40, ly; ly += 86
        else:
            x, y = 900, ry; ry += 86
        nodes.append(node_for(s, t, k, nid, x, y, 270, 68, 'fact'))
        for tag, joincol in fact_edges(s, t):
            if tag in dim_id:
                edges.append({'src': nid, 'tgt': dim_id[tag], 'label': joincol, 'dashed': False})
    # cross-domain bridges: other business areas that join via the same shared table
    my = domain_grains.get(dg, set())
    py = 70
    for odg in [2, 3, 4, 5, 6, 7, 8, 9, 10, 11]:
        if odg == dg:
            continue
        shared = (my & domain_grains.get(odg, set())) & {'Unit', 'Lease', 'Res', 'GL'}
        anchors = {GRAIN_DIM[g] for g in shared if GRAIN_DIM[g] in dim_id}
        if not anchors:
            continue
        pid = f"br{odg}"
        nodes.append({'id': pid, 'title': '→ ' + DIAG_NAME[odg], 'tech': 'related business area',
                      'links': [], 'fs': 10, 'x': 1250, 'y': py, 'w': 230, 'h': 54, 'kind': 'bridge'})
        py += 72
        for a in anchors:
            edges.append({'src': pid, 'tgt': dim_id[a], 'label': GRAIN_EDGE[a], 'dashed': True})
    return nodes, edges


def app_model(dg):
    own = sorted(by_diag.get(dg, []))
    own_names = {(s, t) for s, t, k, r in own}
    ext = set()
    page_fks = []
    for fs, ft, fc, ts_, tt, tc in fks:
        if classify(ft) == dg:
            page_fks.append((fs, ft, fc, ts_, tt, tc))
            if (ts_, tt) not in own_names:
                ext.add((ts_, tt))
    nodes, nid_of = [], {}
    cols_n, x0, y0, dx, dy = 4, 40, 40, 290, 110
    for i, (s, t, k, r) in enumerate(own):
        nid = f"n{i}"
        nid_of[(s, t)] = nid
        x = x0 + (i % cols_n) * dx
        y = y0 + (i // cols_n) * dy
        hub = t in ('auth_user', 'expense_report', 'expense')
        nodes.append(node_for(s, t, k, nid, x, y, 250, 66, 'hub' if hub else 'app'))
    base_rows = (len(own) + cols_n - 1) // cols_n
    for j, (s, t) in enumerate(sorted(ext)):
        nid = f"x{j}"
        nid_of[(s, t)] = nid
        x = x0 + (j % cols_n) * dx
        y = y0 + (base_rows + 1) * dy + (j // cols_n) * dy
        nodes.append({'id': nid, 'title': friendly_title(t), 'tech': f"{s}.{t} (other page)",
                      'links': [], 'x': x, 'y': y, 'w': 250, 'h': 60, 'kind': 'ext'})
    edges = []
    for fs, ft, fc, ts_, tt, tc in page_fks:
        a, b = nid_of.get((fs, ft)), nid_of.get((ts_, tt))
        if a and b:
            edges.append({'src': a, 'tgt': b, 'label': fc, 'dashed': False})
    return nodes, edges


def dims_model():
    nodes = []
    cols_n, x0, y0, dx, dy = 4, 40, 40, 300, 100
    for i, (s, t, k, r) in enumerate(sorted(by_diag.get(1, []))):
        x = x0 + (i % cols_n) * dx
        y = y0 + (i // cols_n) * dy
        nodes.append(node_for(s, t, k, f"n{i}", x, y, 260, 66, 'dim'))
    return nodes, []


def lineage_model():
    groups = defaultdict(list)
    for s, t, k, r in live:
        groups[base(t)].append((s, t, k, r))
    def rank(s, t):
        if s == 'analytics' and not t.startswith('vw'):
            return 0
        if s == 'analytics':
            return 1
        if 'drill' in t:
            return 3
        return 2
    layers = ['raw', 'bi', 'serve', 'drill']
    nodes, edges = [], []
    # snake-wrap long chains so the canvas isn't absurdly wide (keeps boxes large on screen)
    # Bigger, readable boxes; 4-across (wider boxes) and this page scrolls (no fit-to-height).
    # Longest chains first so the layout is tidy.
    MAXCOL, STEP, SUB, BW, BH = 4, 285, 90, 255, 72
    y, idx = 40, 0
    for g in sorted(groups, key=lambda gk: (-len(groups[gk]), gk)):
        members = sorted(groups[g], key=lambda m: rank(m[0], m[1]))
        if len(members) < 2:
            continue
        rows = (len(members) + MAXCOL - 1) // MAXCOL
        prev = None
        for c, (s, t, k, r) in enumerate(members):
            row, pos = divmod(c, MAXCOL)
            if row % 2 == 1:                       # reverse odd rows so the chain reads as a snake
                pos = MAXCOL - 1 - pos
            nid = f"n{idx}"; idx += 1
            nodes.append({'id': nid, 'title': friendly_title(t), 'tech': f"{s}.{t}", 'links': [],
                          'fs': 12.5, 'tfs': 8, 'x': 30 + pos * STEP, 'y': y + row * SUB, 'w': BW, 'h': BH,
                          'kind': layers[rank(s, t)]})
            if prev:
                edges.append({'src': prev, 'tgt': nid, 'label': '', 'dashed': True})
            prev = nid
        y += rows * SUB + 18
    return nodes, edges


def lineage_table_html():
    """Render lineage as a readable 4-stage table: Raw → Cleaned (BI) → Serving → Drill-through,
    one chain per row, cells color-coded by layer."""
    groups = defaultdict(list)
    for s, t, k, r in live:
        groups[base(t)].append((s, t, k, r))

    def rank(s, t):
        if s == 'analytics' and not t.startswith('vw'):
            return 0
        if s == 'analytics':
            return 1
        if 'drill' in t:
            return 3
        return 2

    rows = []
    for g in sorted(groups):
        members = groups[g]
        if len(members) < 2:
            continue
        cells = {0: [], 1: [], 2: [], 3: []}
        for s, t, k, r in members:
            cells[rank(s, t)].append((s, t))
        rows.append(cells)
    # tidiest reading order: by the raw/earliest source name
    def sort_key(cells):
        for ly in range(4):
            if cells[ly]:
                return cells[ly][0][1]
        return ''
    rows.sort(key=sort_key)

    headers = ['Raw source', 'Cleaned (BI)', 'Serving copy', 'Drill-through (page)']
    out = ['<table class="lin"><thead><tr>']
    out += [f'<th>{h}</th>' for h in headers]
    out.append('</tr></thead><tbody>')
    for cells in rows:
        names = ' '.join(f"{s}.{t}".lower() for ly in cells.values() for s, t in ly)
        out.append(f'<tr class="nd" data-name="{esc(names)}">')
        for ly in range(4):
            items = cells[ly]
            if not items:
                out.append('<td class="empty">–</td>')
            else:
                inner = ''.join(
                    f'<div class="it"><span class="ttl">{esc(friendly_title(t))}</span>'
                    f'<span class="tech">{esc(s)}.{esc(t)}</span></div>' for s, t in items)
                out.append(f'<td class="ly{ly}">{inner}</td>')
        out.append('</tr>')
    out.append('</tbody></table>')
    return ''.join(out), f"{len(rows)} lineage chains"


def fk_table_html(dg):
    """Render an app diagram's real foreign keys as a readable table:
    Table → references → Parent (via foreign-key column). Grouped by table."""
    hubs = {'auth_user', 'expense_report', 'expense'}
    rels = [(ft, fc, tt) for fs, ft, fc, ts_, tt, tc in fks if classify(ft) == dg]
    rels.sort(key=lambda x: (x[0], x[2], x[1]))
    out = ['<table class="lin fk"><thead><tr><th>Table</th><th>References</th>'
           '<th>Via foreign key</th></tr></thead><tbody>']
    prev = None
    for ft, fc, tt in rels:
        out.append(f'<tr class="nd" data-name="{esc((ft + " " + tt + " " + fc).lower())}">')
        if ft != prev:
            out.append(f'<td class="child"><span class="ttl">{esc(friendly_title(ft))}</span>'
                       f'<span class="tech">{esc(ft)}</span></td>')
            prev = ft
        else:
            out.append('<td class="cont"></td>')
        pc = 'hub' if tt in hubs else 'parent'
        out.append(f'<td class="{pc}"><span class="ttl">{esc(friendly_title(tt))}</span>'
                   f'<span class="tech">{esc(tt)}</span></td>')
        out.append(f'<td class="via">{esc(fc)}</td></tr>')
    out.append('</tbody></table>')
    return ''.join(out), f"{len(rels)} foreign keys"


def conceptual_model():
    """Hand-authored business overview: core concepts + business areas, plain-English links."""
    core = [('ep', 'Equity Partner / Owner', 'Investors & owners behind each property'),
            ('prop', 'Property', 'Communities we own or manage'),
            ('unit', 'Unit', 'Individual apartments'),
            ('lease', 'Lease', 'Rental agreements, over time'),
            ('res', 'Resident', 'The people who live there')]
    cx = {'ep': 60, 'prop': 520, 'unit': 980, 'lease': 1440, 'res': 1900}
    nodes = []
    for key, lab, desc in core:
        nodes.append({'id': key, 'title': lab, 'tech': desc, 'tfs': 18, 'links': [], 'fs': 29,
                      'x': cx[key], 'y': 300, 'w': 384, 'h': 162, 'kind': 'core'})
    topics = [
        ('t_fin', 'Financials', 'prop', 40, 'reports', 'Income, budgets, GL, card spend'),
        ('t_mkt', 'Marketing & Leads', 'prop', 580, 'generates', 'Prospects, tours, sources, reviews'),
        ('t_occ', 'Occupancy & Availability', 'unit', 40, 'tracked by', "Who's in, who's out, exposure"),
        ('t_mnt', 'Maintenance & Turns', 'unit', 580, 'serviced by', 'Service requests, make-readies, rehab'),
        ('t_ren', 'Renewals & Trade-Outs', 'lease', 40, 'produces', 'Renewal offers & rent changes'),
        ('t_con', 'Concessions', 'lease', 580, 'offers', 'Discounts & move-in incentives'),
        ('t_del', 'Delinquency & Collections', 'res', 40, 'may incur', 'Balances owed & collections'),
        ('t_dem', 'Demographics', 'res', 580, 'described by', 'Age, income, employment'),
    ]
    edges = []
    for tid, lab, anchor, ty, verb, desc in topics:
        nodes.append({'id': tid, 'title': lab, 'tech': desc, 'tfs': 17, 'links': [], 'fs': 27,
                      'x': cx[anchor], 'y': ty, 'w': 384, 'h': 150, 'kind': 'topic'})
        edges.append({'src': anchor, 'tgt': tid, 'label': verb, 'dashed': False})
    edges += [
        {'src': 'ep', 'tgt': 'prop', 'label': 'owns', 'dashed': False},
        {'src': 'prop', 'tgt': 'unit', 'label': 'has many', 'dashed': False},
        {'src': 'unit', 'tgt': 'lease', 'label': 'leased over time', 'dashed': False},
        {'src': 'lease', 'tgt': 'res', 'label': 'signed by', 'dashed': False},
    ]
    return nodes, edges


def master_map_model():
    """Whole database on one page: shared dimensions in the center, every area clustered around them."""
    hub = [('PROP', 'dim_info_property', 'Property'), ('UNIT', 'dim_unit', 'Unit'),
           ('RES', 'resident dim', 'Resident'), ('GL', 'dim_income_budget_category', 'GL Account'),
           ('DATE', 'dimdate', 'Calendar')]
    nodes, edges, dim_id = [], [], {}
    # bigger boxes/text with tight gaps; this page skips the auto-spread (render_svg stretch=False)
    HUB_W, HUB_H, CL_W, CL_H = 280, 92, 340, 100
    left_x, right_x, cxh = 30, 1360, 730        # wider gaps to fill horizontal space; W ≈ 1740
    dy = 60
    for tag, lab, disp in hub:
        nid = 'hub_' + tag
        dim_id[tag] = nid
        nodes.append({'id': nid, 'title': disp, 'tech': lab, 'tfs': 10, 'links': [], 'fs': 18,
                      'x': cxh, 'y': dy, 'w': HUB_W, 'h': HUB_H, 'kind': 'dim'})
        dy += 118

    def place(col_x, lst):
        yy = 36
        for dgd in lst:
            tbls = by_diag.get(dgd, [])
            ex = ', '.join(friendly_title(t) for s, t, k, r in tbls[:2])
            cid = f"dom{dgd}"
            nodes.append({'id': cid, 'title': DIAG_NAME[dgd], 'tech': f"{len(tbls)} tables · e.g. {ex}",
                          'tfs': 10, 'links': [], 'fs': 16, 'x': col_x, 'y': yy,
                          'w': CL_W, 'h': CL_H, 'kind': 'topic'})
            yy += 120
            gg = domain_grains.get(dgd, set())
            tags = (['PROP'] if 'Prop' in gg else []) + (['UNIT'] if {'Unit', 'Lease'} & gg else []) \
                + (['RES'] if 'Res' in gg else []) + (['GL'] if 'GL' in gg else [])
            for tg in tags:
                if tg in dim_id:
                    edges.append({'src': cid, 'tgt': dim_id[tg], 'label': GRAIN_EDGE[tg], 'dashed': False})
    place(left_x, [2, 4, 6, 8, 10])
    place(right_x, [3, 5, 7, 9, 11])
    return nodes, edges


def dim_pipeline_model():
    """ETL build flow for the main dimension tables:
    raw source report -> staging table -> temp table (clean/merge) -> final dim table.
    Reverse-engineered from staging.sp_insert_update_dim_info_property(),
    staging.sp_insert_dim_unit(), staging.sp_insert_unit_amenities_hist() and
    staging.sp_populate_income_budget_categories()."""
    SRC, STG, TMP, FIN = 30, 330, 640, 950
    nodes, edges = [], []

    def box(nid, title, tech, x, y, kind, w=195, h=58):
        nodes.append({'id': nid, 'title': title, 'tech': tech, 'tfs': 8, 'links': [],
                      'fs': 10.5, 'x': x, 'y': y, 'w': w, 'h': h, 'kind': kind})

    def link(a, b, label='', dashed=False):
        edges.append({'src': a, 'tgt': b, 'label': label, 'dashed': dashed})

    # dim_info_property (top swimlane)
    box('a_s1', 'entities.csv', 'entities file', SRC, 60, 'src')
    box('a_s2', 'Acquisitions', 'acquisitions report', SRC, 156, 'src')
    box('a_s3', 'RevenueMgmt PropertyInfo', 'RM Excel (.xlsm)', SRC, 252, 'src')
    box('a_g1', 'Entities', 'staging.entities_stage', STG, 60, 'stg')
    box('a_g2', 'Acquisitions', 'staging.property_acquisition_stage', STG, 156, 'stg')
    box('a_g3', 'Property Info', 'staging.property_info_stage', STG, 252, 'stg')
    box('a_t1', 'Acquisition dates', 'temp_property_acquisation', TMP, 100, 'tmp', w=195)
    box('a_t2', 'Combined property', 'temporary_table_dim_property', TMP, 188, 'tmp', w=195)
    box('a_dim', 'dim_info_property', 'analytics.dim_info_property', FIN, 144, 'final', w=188, h=68)
    link('a_s1', 'a_g1'); link('a_s2', 'a_g2'); link('a_s3', 'a_g3')
    link('a_g2', 'a_t1')
    link('a_g1', 'a_t2'); link('a_g3', 'a_t2'); link('a_t1', 'a_t2')
    link('a_t2', 'a_dim', 'merge')

    # dim_unit (bottom swimlane)
    usrc = [('b_s1', 'All Units export', 'b_g1', 'All Units', 'staging.all_units_stage'),
            ('b_s2', 'Unit Availability', 'b_g2', 'Unit Availability', 'staging.unit_availability_data_stage'),
            ('b_s3', 'Turnover report', 'b_g3', 'Turnover', 'staging.unit_turnover_stage'),
            ('b_s4', 'Lease Details', 'b_g4', 'Lease Details', 'staging.lease_details_stage'),
            ('b_s5', 'Friday Renewals', 'b_g5', 'Friday Renewals', 'staging.load_stage_friday_renewals_data')]
    y0 = 372
    for i, (sid, sname, gid, gname, gtech) in enumerate(usrc):
        y = y0 + i * 92
        box(sid, sname, 'unit / rent-roll export', SRC, y, 'src')
        box(gid, gname, gtech, STG, y, 'stg')
        link(sid, gid)
    midy = y0 + 2 * 92
    box('b_tmp', 'tmp_dim_unit', 'temp - clean + resolve property #', TMP, midy, 'tmp', w=195, h=68)
    box('b_dim', 'dim_unit', 'analytics.dim_unit', FIN, midy, 'final', w=188, h=68)
    for _sid, _sn, gid, _gn, _gt in usrc:
        link(gid, 'b_tmp')
    link('b_tmp', 'b_dim', 'merge')
    # dim_unit resolves its property number from dim_info_property
    link('a_dim', 'b_tmp', 'property # lookup', dashed=True)

    # dim_unit_amenties_hist (amenities swimlane) — sp_insert_unit_amenities_hist()
    box('c_s1', 'Unit Amenities export', 'amenities export (.csv)', SRC, 910, 'src')
    box('c_g1', 'Unit Amenities', 'staging.unit_amenties_report_stage', STG, 910, 'stg')
    box('c_t1', 'Resolve onsite ID', 'temp_get_onsite_id', TMP, 864, 'tmp', w=195)
    box('c_t2', 'Clean + match unit', 'tmp_unit_amenties_report', TMP, 952, 'tmp', w=195)
    box('c_dim', 'dim_unit_amenties_hist', 'analytics.dim_unit_amenties_hist', FIN, 910, 'final', w=188, h=68)
    link('c_s1', 'c_g1')
    link('c_g1', 'c_t1'); link('c_g1', 'c_t2'); link('c_t1', 'c_t2')
    link('c_t2', 'c_dim', 'merge')
    # amenities resolves onsite id from dim_info_property and the unit key from dim_unit
    link('a_dim', 'c_t1', 'onsiteid', dashed=True)
    link('b_dim', 'c_t2', 'unit match', dashed=True)

    # dim_income_budget_category (GL category swimlane) — sp_populate_income_budget_categories()
    box('d_s1', 'Income Statement', 'income statement (.csv)', SRC, 1076, 'src')
    box('d_s2', 'Budget', 'budget statement (.csv)', SRC, 1168, 'src')
    box('d_g1', 'Income Statement', 'staging.income_statement_stage', STG, 1076, 'stg')
    box('d_g2', 'Budget', 'staging.budget_statement_stage', STG, 1168, 'stg')
    box('d_t1', 'Distinct categories', 'temp_category', TMP, 1078, 'tmp', w=195)
    box('d_t2', 'Assign id + parent', 'wrk_new_income_budget_categories', TMP, 1166, 'tmp', w=195)
    box('d_dim', 'dim_income_budget_category', 'analytics.dim_income_budget_category', FIN, 1122, 'final', w=188, h=68)
    link('d_s1', 'd_g1'); link('d_s2', 'd_g2')
    link('d_g1', 'd_t1'); link('d_g2', 'd_t1')
    link('d_t1', 'd_t2')
    link('d_t2', 'd_dim', 'merge')
    return nodes, edges


def fact_pipeline_model():
    """ETL build flow for the fact tables:
    raw source report -> staging table -> temp table (clean/merge) -> final fact table.
    Reverse-engineered from staging.sp_insert_fact_availability_history().
    fact_availability_history is built from 3 unit/rent-roll exports: the Unit Availability
    board, the All Units export (floor plan), and the Unit Availability Report (UAR, pricing).
    Each lands in a staging table, gets cleaned/merged in temp tables (with the onsite ID and
    unit key resolved from dim_info_property / dim_unit), then merged into the fact (only rows
    that differ from each unit's latest snapshot are appended). The dims sit in their own level
    between the temp tables and the fact; dashed lines are the cross-dim lookups."""
    # 5 columns: source -> staging -> temp -> dim -> fact
    SRC, STG, TMP, DIM, FIN = 30, 330, 640, 950, 1240
    nodes, edges = [], []

    def box(nid, title, tech, x, y, kind, w=195, h=58):
        nodes.append({'id': nid, 'title': title, 'tech': tech, 'tfs': 8, 'links': [],
                      'fs': 10.5, 'x': x, 'y': y, 'w': w, 'h': h, 'kind': kind})

    def link(a, b, label='', dashed=False):
        edges.append({'src': a, 'tgt': b, 'label': label, 'dashed': dashed})

    # fact_availability_history (single swimlane for now; more facts to be added later)
    # --- sources -> staging ---
    box('av_s1', 'Unit Availability', 'unit / rent-roll export', SRC, 60, 'src')
    box('av_s2', 'All Units export', 'unit / rent-roll export', SRC, 156, 'src')
    box('av_s3', 'Unit Availability Report', 'UAR pricing export', SRC, 300, 'src')
    box('av_g1', 'Unit Availability', 'staging.unit_availability_data_stage', STG, 60, 'stg')
    box('av_g2', 'All Units', 'staging.all_units_stage', STG, 156, 'stg')
    box('av_g3', 'Unit Availability Report', 'staging.unit_availbility_report_stage', STG, 300, 'stg')
    link('av_s1', 'av_g1'); link('av_s2', 'av_g2'); link('av_s3', 'av_g3')

    # --- temp tables (clean + merge) ---
    box('av_t1', 'Clean availability', 'availability_stage_temp_table', TMP, 108, 'tmp')
    box('av_t2', 'Resolve onsite ID', 'temp_get_onsite_id', TMP, 252, 'tmp')
    box('av_t3', 'Match pricing', 'temp_unit_availability_report_price', TMP, 348, 'tmp')
    link('av_g1', 'av_t1'); link('av_g2', 'av_t1')          # availability + floor plan
    link('av_g3', 'av_t2')                                  # distinct property names -> onsite id
    link('av_g3', 'av_t3'); link('av_t2', 'av_t3')          # report rows, keyed by onsite id

    # --- conformed dims (own level; built in the Dim Build Flow) feeding the temps ---
    box('av_dimp', 'dim_info_property', 'analytics.dim_info_property', DIM, 60, 'dimref', w=188)
    box('av_dimu', 'dim_unit', 'analytics.dim_unit', DIM, 348, 'dimref', w=188)
    link('av_dimp', 'av_t2', 'onsite ID', dashed=True)      # entity name -> onsiteid
    link('av_dimu', 'av_t1', 'unit key', dashed=True)       # resolve site_id_property_unit_number
    link('av_dimu', 'av_t3', 'unit match', dashed=True)

    # --- final fact (after the dim level) ---
    box('av_fact', 'fact_availability_history', 'analytics.fact_availability_history', FIN, 192, 'factf', w=188, h=68)
    link('av_t1', 'av_fact', 'merge')
    link('av_t3', 'av_fact', 'merge')

    # ---- one more fact per business domain, same source -> staging -> temp -> dim -> fact shape ----
    # Each reverse-engineered from its build stored procedure (named in the comments).
    def simple_lane(p, y, s_title, s_tech, g_title, g_tech, t_title, t_tech,
                    f_title, f_tech, dim_label, merge_label,
                    dim_title='dim_unit', dim_tech='analytics.dim_unit'):
        """A single-source fact lane: raw report -> staging -> temp (clean/resolve) ->
        fact, with one shared dim resolved on the way in (drawn above the row so the
        temp->fact line stays clear)."""
        box(f'{p}_s', s_title, s_tech, SRC, y, 'src')
        box(f'{p}_g', g_title, g_tech, STG, y, 'stg')
        box(f'{p}_t', t_title, t_tech, TMP, y, 'tmp')
        box(f'{p}_dim', dim_title, dim_tech, DIM, y - 74, 'dimref', w=188)
        box(f'{p}_f', f_title, f_tech, FIN, y - 5, 'factf', w=188, h=68)
        link(f'{p}_s', f'{p}_g'); link(f'{p}_g', f'{p}_t')
        link(f'{p}_dim', f'{p}_t', dim_label, dashed=True)
        link(f'{p}_t', f'{p}_f', merge_label)

    # Finance — fact_income_statement & fact_budget_statement (sp_populate_income_budget_fact_table):
    # two parallel feeds sharing the same two dims (property + GL category).
    box('ib_s1', 'Income Statement', 'income statement (.csv)', SRC, 560, 'src')
    box('ib_g1', 'Income Statement', 'staging.income_statement_stage', STG, 560, 'stg')
    box('ib_t1', 'Resolve property + category', 'temporary_table_fact_income_statement', TMP, 560, 'tmp')
    box('ib_f1', 'fact_income_statement', 'analytics.fact_income_statement', FIN, 560, 'factf', w=188, h=68)
    box('ib_s2', 'Budget', 'budget statement (.csv)', SRC, 800, 'src')
    box('ib_g2', 'Budget', 'staging.budget_statement_stage', STG, 800, 'stg')
    box('ib_t2', 'Resolve property + category', 'temporary_table_fact_budget_statement', TMP, 800, 'tmp')
    box('ib_f2', 'fact_budget_statement', 'analytics.fact_budget_statement', FIN, 800, 'factf', w=188, h=68)
    box('ib_dimp', 'dim_info_property', 'analytics.dim_info_property', DIM, 650, 'dimref', w=188)
    box('ib_dimc', 'dim_income_budget_category', 'analytics.dim_income_budget_category', DIM, 720, 'dimref', w=188)
    link('ib_s1', 'ib_g1'); link('ib_g1', 'ib_t1'); link('ib_t1', 'ib_f1', 'merge')
    link('ib_s2', 'ib_g2'); link('ib_g2', 'ib_t2'); link('ib_t2', 'ib_f2', 'merge')
    link('ib_dimp', 'ib_t1', 'property', dashed=True); link('ib_dimp', 'ib_t2', 'property', dashed=True)
    link('ib_dimc', 'ib_t1', 'GL category', dashed=True); link('ib_dimc', 'ib_t2', 'GL category', dashed=True)

    # Leasing — fact_lease (sp_insert_update_fact_lease)
    simple_lane('le', 960, 'Lease Details', 'unit / rent-roll export',
                'Lease Details', 'staging.lease_details_stage',
                'Clean + resolve unit', 'tmp_table_lease',
                'fact_lease', 'analytics.fact_lease', 'unit key', 'upsert')
    # Renewals — fact_lease_expiration_renewal (sp_insert_update_fact_lease_expiration_renewal)
    simple_lane('lr', 1120, 'Lease Expiration / Renewal', 'renewal-decision export',
                'Lease Exp / Renewal', 'staging.lease_expiration_stage',
                'Clean + resolve unit', 'tmp_table_lease_exp_re',
                'fact_lease_expiration_renewal', 'analytics.fact_lease_expiration_renewal',
                'unit key', 'append deltas')
    # Maintenance & Turns — fact_turnover_history (sp_insert_fact_turnover_history)
    simple_lane('tu', 1280, 'Unit Turnover', 'turnover export',
                'Unit Turnover', 'staging.unit_turnover_stage',
                'Clean + resolve unit', 'turnover_stage_temp_table',
                'fact_turnover_history', 'analytics.fact_turnover_history',
                'unit + floor plan', 'snapshot diff')
    # Collections — fact_delinquent_history (sp_fact_delinquent_history)
    simple_lane('de', 1440, 'Delinquency Report', 'aged-receivables export',
                'Delinquency', 'staging.delinquent_report_stage',
                'Aggregate + resolve unit', 'delinquent_stage_temp_table',
                'fact_delinquent_history', 'analytics.fact_delinquent_history',
                'unit + property', 'daily snapshot')
    return nodes, edges


# ---------- SVG renderer ----------
def esc(x):
    return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;'))


def sign(v):
    return (v > 0) - (v < 0)


def build_legend(kinds, W, lfs=20):
    """A compact color key drawn in the top band of each diagram (only colors it uses).
    lfs = legend label font size; everything else scales off it."""
    order = ['core', 'topic', 'dim', 'fact', 'app', 'hub', 'ext', 'raw', 'bi', 'serve', 'drill',
             'src', 'stg', 'tmp', 'final', 'dimref', 'factf']
    entries = [(KIND_LABEL[k], COLOR[k][0], COLOR[k][1]) for k in order if k in kinds]
    if not entries:
        return [], 0
    key_fs = lfs + 2
    sw = lfs + 4
    cw = lfs * 0.58
    x0 = 22 + 4 * key_fs * 0.6 + 12
    rowH, y0 = sw + 18, 10
    frags = [f'<text x="16" y="{y0 + sw + 2:.0f}" font-size="{key_fs}" font-weight="bold" '
             f'fill="#1C2C4A">Key:</text>']
    x, row = x0, 0
    for label, fill, stroke in entries:
        item_w = sw + 10 + len(label) * cw + 28
        if x + item_w > W - 16 and x > x0:
            row += 1
            x = x0
        yy = y0 + row * rowH
        frags.append(f'<rect x="{x:.0f}" y="{yy}" width="{sw}" height="{sw}" rx="{sw*0.22:.0f}" '
                     f'fill="{fill}" stroke="{stroke}" stroke-width="{max(1.6, lfs*0.11):.2f}"/>')
        frags.append(f'<text x="{x + sw + 9:.0f}" y="{yy + sw - 6:.0f}" font-size="{lfs}" '
                     f'fill="#333">{esc(label)}</text>')
        x += item_w
    return frags, y0 + (row + 1) * rowH + 10


def render_svg(nodes, edges, stretch=True, edge_fs=9.5, legend_fs=20, target_ratio=2.8,
               box_rx=6, box_sw=1.6):
    by_id = {n['id']: n for n in nodes}
    # Spread boxes horizontally so the diagram's proportions fill a landscape area.
    # This only widens the gaps between boxes (their size is unchanged) until the
    # aspect ratio reaches TARGET — so the diagram fills the page width instead of
    # leaving whitespace, without shrinking the boxes. Only stretches, never compresses.
    MAX_STRETCH = 2.4
    if stretch and nodes:
        minx = min(n['x'] for n in nodes)
        cw = max(n['x'] + n['w'] for n in nodes) - minx
        ch = max(n['y'] + n['h'] for n in nodes) - min(n['y'] for n in nodes)
        _, prov_pad = build_legend({n['kind'] for n in nodes}, cw + 80, legend_fs)
        h_full = ch + prov_pad + 80
        if cw > 0 and cw < h_full * target_ratio:
            factor = min(h_full * target_ratio / cw, MAX_STRETCH)
            for n in nodes:
                n['x'] = minx + (n['x'] - minx) * factor
    W = max((n['x'] + n['w'] for n in nodes), default=400) + 40
    legend_frags, top_pad = build_legend({n['kind'] for n in nodes}, W, legend_fs)
    for n in nodes:                       # shift content down to clear the legend band
        n['y'] += top_pad
    H = max((n['y'] + n['h'] for n in nodes), default=300) + 40
    # explicit width/height give the SVG an intrinsic size + ratio, so CSS
    # max-width/max-height scale the whole diagram to fit the visible area (contain).
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
           f'font-family="DM Sans, Inter, system-ui, sans-serif">']
    out.append('<defs><marker id="arr" markerWidth="9" markerHeight="9" refX="8" refY="4" '
               'orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#888"/></marker></defs>')
    out.append(f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>')
    out.extend(legend_frags)
    edge_labels = []
    # edge lines first (under boxes); their labels are drawn on top afterwards
    for e in edges:
        s, t = by_id[e['src']], by_id[e['tgt']]
        scx, scy = s['x'] + s['w'] / 2, s['y'] + s['h'] / 2
        tcx, tcy = t['x'] + t['w'] / 2, t['y'] + t['h'] / 2
        dx, dy = tcx - scx, tcy - scy
        if abs(dx) >= abs(dy):
            sx, sy = scx + sign(dx) * s['w'] / 2, scy
            tx, ty = tcx - sign(dx) * t['w'] / 2, tcy
        else:
            sx, sy = scx, scy + sign(dy) * s['h'] / 2
            tx, ty = tcx, tcy - sign(dy) * t['h'] / 2
        dash = ' stroke-dasharray="5,4"' if e['dashed'] else ''
        out.append(f'<g class="ed" data-s="{esc(e["src"])}" data-t="{esc(e["tgt"])}">')
        out.append(f'<line x1="{sx:.0f}" y1="{sy:.0f}" x2="{tx:.0f}" y2="{ty:.0f}" '
                   f'stroke="#9aa7b8" stroke-width="1.4"{dash} marker-end="url(#arr)"/>')
        out.append('</g>')
        lbl = friendly_edge(e['label'])
        if lbl:
            edge_labels.append(((sx + tx) / 2, (sy + ty) / 2, lbl))
    # boxes
    for n in nodes:
        fill, stroke = COLOR[n['kind']]
        tc, sc, lc = TEXT.get(n['kind'], TEXT_DEFAULT)
        cxm = n['x'] + n['w'] / 2
        dname = esc((n['title'] + ' ' + (n.get('tech') or '')).lower())
        out.append(f'<g class="nd" data-id="{esc(n["id"])}" data-name="{dname}">')
        out.append(f'<rect x="{n["x"]}" y="{n["y"]}" width="{n["w"]}" height="{n["h"]}" rx="{box_rx}" '
                   f'fill="{fill}" stroke="{stroke}" stroke-width="{box_sw}"/>')
        maxw = n['w'] - 16
        title_fs = n.get('fs', 11)
        lines = [(n['title'], title_fs, 'bold', tc, 0.60)]
        if n.get('tech'):
            lines.append((n['tech'], n.get('tfs', 7.5), 'normal', sc, 0.52))
        if n.get('links'):
            lines.append(('⇄ ' + ', '.join(n['links']), 8.5, 'normal', lc, 0.56))
        lh = max(14, max(ln[1] for ln in lines) + 4)   # line spacing scales with the largest font
        cy = n['y'] + (n['h'] - len(lines) * lh) / 2 + title_fs
        for txt, fs, fw, col, fac in lines:
            # squeeze any line that would be wider than the box so it can't spill out
            tl = f' textLength="{maxw:.0f}" lengthAdjust="spacingAndGlyphs"' if len(txt) * fs * fac > maxw else ''
            out.append(f'<text x="{cxm:.0f}" y="{cy:.0f}" font-size="{fs}" font-weight="{fw}" '
                       f'fill="{col}" text-anchor="middle"{tl}>{esc(txt)}</text>')
            cy += lh
        out.append('</g>')
    # edge labels on top, so a label wider than the gap is never hidden behind a box
    for mx, my, lbl in edge_labels:
        lw = len(lbl) * edge_fs * 0.6 + 8
        rh = edge_fs + 6
        out.append(f'<rect x="{mx - lw/2:.0f}" y="{my - rh/2:.0f}" width="{lw:.0f}" height="{rh:.0f}" '
                   f'rx="3" fill="#ffffff" stroke="#e2e8f0"/>')
        out.append(f'<text x="{mx:.0f}" y="{my + edge_fs*0.34:.0f}" font-size="{edge_fs}" '
                   f'fill="#33617a" text-anchor="middle">{esc(lbl)}</text>')
    out.append('</svg>')
    return "".join(out), W, H


# Active diagrams. The rest are parked below — uncomment to bring any back.
PAGE_DEFS = [('Big Picture', 'Big Picture — How It All Connects', conceptual_model()),
             ('Dim Build Flow', 'How the Main Dimension Tables Are Built', dim_pipeline_model()),
             ('Fact Build Flow', 'How the Fact Tables Are Built', fact_pipeline_model())]
# --- parked for later ---
# PAGE_DEFS.append(('Master Map', 'Master Map — The Whole Database on One Page', master_map_model()))
# PAGE_DEFS.append(('Data Flow', 'Data Flow & Lineage (technical view)', lineage_model()))
# PAGE_DEFS.append(('Shared Tables', '1. ' + DIAG_NAME[1], dims_model()))
# for dg in [2, 3, 4, 5, 6, 7, 8]:
#     PAGE_DEFS.append((DIAG_NAME[dg], f'{dg}. ' + DIAG_NAME[dg], warehouse_model(dg)))
# for dg in [9, 10, 11]:
#     PAGE_DEFS.append((DIAG_NAME[dg], f'{dg}. ' + DIAG_NAME[dg], app_model(dg)))

# clear stale SVGs from a previous run
for old in os.listdir(IMG):
    if old.endswith('.svg'):
        os.remove(os.path.join(IMG, old))

APP_TABLE = {DIAG_NAME[9]: 9, DIAG_NAME[10]: 10, DIAG_NAME[11]: 11}  # FK-table diagrams
svgs = []
for i, (short, title, model) in enumerate(PAGE_DEFS):
    slug = re.sub(r'[^a-z0-9]+', '-', short.lower()).strip('-')
    if short == 'Data Flow':                      # rendered as a readable table, not an SVG
        body, count_label = lineage_table_html()
    elif short in APP_TABLE:                       # app foreign-key tables
        body, count_label = fk_table_html(APP_TABLE[short])
    else:
        nodes, edges = model
        svg, W, H = render_svg(nodes, edges,
                               stretch=(short not in ('Master Map', 'Dim Build Flow', 'Fact Build Flow')),
                               edge_fs=(18 if short == 'Big Picture' else 9.5),
                               legend_fs=(32 if short == 'Big Picture'
                                          else 13 if short in ('Dim Build Flow', 'Fact Build Flow') else 20),
                               target_ratio=(3.3 if short == 'Big Picture' else 2.8),
                               box_rx=(14 if short == 'Big Picture' else 6),
                               box_sw=(2.8 if short == 'Big Picture' else 1.6))
        with open(os.path.join(IMG, f"{i:02d}_{slug}.svg"), 'w', encoding='utf-8') as f:
            f.write(svg)
        body, count_label = svg, f"{len(nodes)} boxes, {len(edges)} links"
    svgs.append((f"sec{i}", title, count_label, body, SUMMARIES.get(short, ''), short))

nav = "".join(f'<a class="tab" data-t="{a}">{esc(sh)}</a>' for a, ti, cl, body, desc, sh in svgs)
STYLE = (
    "@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&display=swap');"
    ":root{--navy:#1C2C4A;--aqua:#59E6F6;--bg:#FDFCFA;--bg2:#F9F8F5;--bdr:#ECEAE5;--bdr2:#D5D3CD;"
    "--t1:#1D1B18;--t2:#6D6A63;--t3:#A8A49D}"
    "*{box-sizing:border-box}"
    "html,body{overflow-x:hidden}"
    "body{font-family:'DM Sans',Inter,system-ui,sans-serif;margin:0;padding:8px 20px 28px;color:var(--t1);"
    "background:var(--bg);font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}"
    ".hd h1{margin:0;color:var(--navy);font-weight:700;font-size:21px;letter-spacing:-.01em}"
    ".hd .sub{margin:6px 0 0;color:var(--t2);max-width:900px;line-height:1.55}"
    ".bar{position:sticky;top:0;z-index:9;background:rgba(253,252,250,.93);backdrop-filter:blur(6px);"
    "border-bottom:1px solid var(--bdr);padding:8px 0 10px;margin:0 0 4px}"
    "#sb{font-family:inherit;padding:9px 14px;font-size:14px;width:320px;max-width:62%;"
    "border:1px solid var(--bdr2);border-radius:10px;background:#fff;outline:none;color:var(--t1);"
    "transition:border-color .15s,box-shadow .15s}"
    "#sb:focus{border-color:var(--aqua);box-shadow:0 0 0 3px rgba(89,230,246,.25)}"
    "#sc{font-size:12px;color:var(--t3);margin-left:10px}"
    ".jump{margin-top:11px;font-size:12.5px;color:var(--t3);display:flex;flex-wrap:wrap;"
    "align-items:center;gap:7px}"
    ".jump .lbl{color:var(--t3);font-weight:600;margin-right:2px}"
    ".tab{color:var(--navy);text-decoration:none;font-weight:600;white-space:nowrap;cursor:pointer;"
    "padding:5px 12px;border:1px solid var(--bdr2);border-radius:999px;background:#fff;font-size:12.5px;"
    "transition:background .13s,border-color .13s,color .13s}"
    ".tab:hover{border-color:var(--aqua);color:#0e7d92}"
    ".tab.sel{background:var(--navy);color:#fff;border-color:var(--navy)}"
    ".jump a:hover{color:#0e7d92}"
    "section{background:#fff;border:1px solid var(--bdr);border-radius:14px;"
    "box-shadow:0 2px 12px rgba(28,44,74,.05);padding:14px 18px 16px;margin:8px 0 0;scroll-margin-top:80px;"
    "display:none}"
    "section.show{display:block}body.allvis section{display:block}"
    "section.tall svg{max-height:none}"
    # when embedded in an auto-sizing iframe, size the SVG by width only — the
    # vh-based max-height would otherwise depend on the iframe height we set from
    # the content, creating a feedback loop that collapses the frame
    "html.embedded svg{max-height:none}"
    # lineage table (Data Flow view)
    ".lin{width:100%;border-collapse:separate;border-spacing:0 7px;font-size:13px}"
    ".lin th{text-align:left;color:var(--t2);font-weight:700;font-size:11.5px;text-transform:uppercase;"
    "letter-spacing:.05em;padding:2px 12px 6px}"
    ".lin td{vertical-align:top;padding:9px 12px;border:1px solid var(--bdr);background:#fff;border-radius:8px}"
    ".lin td.empty{color:var(--t3);background:var(--bg2);text-align:center;font-size:15px}"
    ".lin td.ly0{background:#f4eff8;border-left:4px solid #9673a6}"
    ".lin td.ly1{background:#eef6ec;border-left:4px solid #82b366}"
    ".lin td.ly2{background:#eef3fb;border-left:4px solid #6c8ebf}"
    ".lin td.ly3{background:#fdf3e8;border-left:4px solid #d79b00}"
    ".lin .it{margin-bottom:5px}.lin .it:last-child{margin-bottom:0}"
    ".lin .ttl{display:block;font-weight:600;color:var(--navy);font-size:13px;line-height:1.25}"
    ".lin .tech{display:block;color:var(--t3);font-size:10.5px}"
    ".lin tr.hit td{outline:2px solid #e8590c;outline-offset:-2px}"
    "body.searching .lin tr:not(.hit){opacity:.28}"
    # foreign-key table (app diagrams)
    ".fk td.child{border-left:4px solid #6c8ebf;background:#eef3fb}"
    ".fk td.parent{border-left:4px solid #82b366;background:#eef6ec}"
    ".fk td.hub{border-left:4px solid #b85450;background:#fdeeee}"
    ".fk td.cont{background:transparent;border:none;border-radius:0}"
    ".fk td.via{color:var(--t2);font-size:12px;vertical-align:middle}"
    "section h2{margin:0;color:var(--navy);font-weight:700;font-size:18px;border-left:4px solid var(--aqua);"
    "padding-left:12px;line-height:1.25}"
    "section h2 .ct{font-size:12.5px;color:var(--t3);font-weight:500}"
    ".desc{color:var(--t2);line-height:1.55;font-size:13.5px;margin:12px 0 14px;background:var(--bg2);"
    "border:1px solid var(--bdr);border-radius:10px;padding:11px 14px}"
    "svg{width:auto;height:auto;max-width:100%;max-height:calc(100vh - 230px);"
    "display:block;margin-left:auto;margin-right:auto;background:transparent}"
    "svg .nd,svg .ed{transition:opacity .12s ease}svg .nd{cursor:default}"
    "svg.hot .nd:not(.on){opacity:.12}svg.hot .ed:not(.on){opacity:.05}"
    ".nd.on>rect{stroke-width:3.4}"
    "body.searching .nd:not(.hit){opacity:.15}"
    ".nd.hit>rect{stroke:#e8590c !important;stroke-width:3.8}")
html = ['<!doctype html><html><head><meta charset="utf-8"><title>Olympus Database Map</title>',
        f'<style>{STYLE}</style></head><body>',
        '<div class="bar"><input id="sb" type="search" placeholder="Search for a table…" '
        'autocomplete="off"><span id="sc"></span>'
        f'<div class="jump"><span class="lbl">Show diagram:</span> {nav}</div></div>']
for a, ti, cl, body, desc, sh in svgs:
    desc_html = f'<p class="desc">{esc(desc)}</p>' if desc else ''
    cls = ' class="tall"' if sh in ('Dim Build Flow', 'Fact Build Flow') else ''
    html.append(f'<section id="{a}"{cls}><h2>{esc(ti)} '
                f'<span class="ct">· {esc(cl)}</span></h2>'
                f'{desc_html}{body}</section>')
html.append(
    '<script>(function(){'
    # detect iframe embedding up front (drives width-only sizing + height reporting)
    'var embedded=window.parent!==window;'
    'if(embedded)document.documentElement.classList.add("embedded");'
    # one-at-a-time diagram filter
    'var sections=[].slice.call(document.querySelectorAll("section"));'
    'var tabs=[].slice.call(document.querySelectorAll(".tab"));'
    'var active=null;'
    'function showOnly(id){active=id;'
    'sections.forEach(function(s){s.classList.toggle("show",s.id===id);});'
    'tabs.forEach(function(t){t.classList.toggle("sel",t.getAttribute("data-t")===id);});'
    'window.scrollTo({top:0,behavior:"smooth"});'
    # switching diagrams changes the page height — tell the host iframe right away
    'postHeight();requestAnimationFrame(postHeight);setTimeout(postHeight,250);}'
    'var sb=document.getElementById("sb"),sc=document.getElementById("sc");'
    'function clearSearch(){if(sb)sb.value="";sc.textContent="";document.body.classList.remove("searching");'
    'document.body.classList.remove("allvis");'
    'document.querySelectorAll(".nd.hit").forEach(function(n){n.classList.remove("hit");});}'
    'tabs.forEach(function(t){t.addEventListener("click",function(){clearSearch();'
    'showOnly(t.getAttribute("data-t"));});});'
    'if(sections.length)showOnly(sections[0].id);'
    # hover spotlight (per svg)
    'document.querySelectorAll("section svg").forEach(function(svg){'
    'var nodes=[].slice.call(svg.querySelectorAll(".nd")),edges=[].slice.call(svg.querySelectorAll(".ed"));'
    'nodes.forEach(function(nd){'
    'nd.addEventListener("mouseenter",function(){var id=nd.getAttribute("data-id"),nb={};nb[id]=1;'
    'edges.forEach(function(ed){var s=ed.getAttribute("data-s"),t=ed.getAttribute("data-t");'
    'if(s===id||t===id){ed.classList.add("on");nb[s]=1;nb[t]=1;}});'
    'nodes.forEach(function(x){if(nb[x.getAttribute("data-id")])x.classList.add("on");});'
    'svg.classList.add("hot");});'
    'nd.addEventListener("mouseleave",function(){svg.classList.remove("hot");'
    'nodes.forEach(function(x){x.classList.remove("on");});'
    'edges.forEach(function(x){x.classList.remove("on");});});});});'
    # search: reveal all diagrams + highlight matches; clearing restores single view
    'sb.addEventListener("input",function(){var q=sb.value.trim().toLowerCase(),'
    'all=[].slice.call(document.querySelectorAll(".nd"));'
    'if(!q){document.body.classList.remove("searching");document.body.classList.remove("allvis");'
    'sc.textContent="";all.forEach(function(n){n.classList.remove("hit");});'
    'if(active)showOnly(active);return;}'
    'document.body.classList.add("searching");document.body.classList.add("allvis");var first=null,c=0;'
    'all.forEach(function(n){if(n.getAttribute("data-name").indexOf(q)>=0){n.classList.add("hit");c++;'
    'if(!first)first=n;}else n.classList.remove("hit");});'
    'sc.textContent=c+" match"+(c===1?"":"es");'
    'if(first)first.closest("section").scrollIntoView({behavior:"smooth",block:"start"});});'
    # when embedded in an iframe, report content height to the parent so the host
    # page can grow the iframe to fit the whole diagram (no inner scrollbar)
    'function postHeight(){if(!embedded)return;try{var h=Math.max(document.body.scrollHeight,'
    'document.documentElement.scrollHeight);parent.postMessage({type:"olydiag-height",height:h},"*");}catch(e){}}'
    'if(embedded){'
    'if(window.ResizeObserver){new ResizeObserver(postHeight).observe(document.body);}'
    'window.addEventListener("load",postHeight);window.addEventListener("resize",postHeight);'
    'postHeight();}'
    '})();</script>')
html.append('</body></html>')
with open(os.path.join(OUT, 'diagrams.html'), 'w', encoding='utf-8') as f:
    f.write("".join(html))

# also publish the self-contained bundle into the Django app's static dir so the
# in-app Database Documentation page (dashboard/db_documentation.html) can serve it
import shutil
STATIC_PUB = os.path.join(ROOT, 'static', 'db-diagrams')
os.makedirs(STATIC_PUB, exist_ok=True)
published = []
for fn in ('diagrams.html', 'olympus-db-diagrams.drawio', '01_inventory.tsv'):
    src = os.path.join(OUT, fn)
    if os.path.exists(src):
        shutil.copy(src, os.path.join(STATIC_PUB, fn))
        published.append(fn)

print(f"Wrote {len(svgs)} SVGs to {IMG}")
print(f"Wrote {os.path.join(OUT, 'diagrams.html')}")
print(f"Published to static/db-diagrams/: {', '.join(published)}")
for a, ti, cl, _b, _d, _s in svgs:
    print(f"  {ti:<45} {cl}")
