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
         'core': ('#1C2C4A', '#1C2C4A'), 'topic': ('#d6f7fb', '#1C2C4A'),
         'bridge': ('#ece3fb', '#8a63c9')}
# per-kind text colors: (title, tech subtitle, link line)
TEXT = {'core': ('#ffffff', '#cdd9ea', '#9fe9f5')}
TEXT_DEFAULT = ('#1C2C4A', '#7a7a7a', '#2a8aa0')
# friendly label per box color, for the in-diagram legend
KIND_LABEL = {'core': 'Core business concept', 'topic': 'Business area', 'dim': 'Shared reference table',
              'fact': 'Data table', 'app': 'App / system table', 'hub': 'Key record',
              'ext': 'External (other page)', 'raw': 'Raw source', 'bi': 'Cleaned (BI) layer',
              'serve': 'App serving copy', 'drill': 'Drill-through (page) layer',
              'bridge': 'Connects to another area'}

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
    MAXCOL, STEP, SUB, BW, BH = 6, 300, 94, 286, 64
    y, idx = 40, 0
    for g in sorted(groups):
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
                          'fs': 13, 'x': 40 + pos * STEP, 'y': y + row * SUB, 'w': BW, 'h': BH,
                          'kind': layers[rank(s, t)]})
            if prev:
                edges.append({'src': prev, 'tgt': nid, 'label': '', 'dashed': True})
            prev = nid
        y += rows * SUB + 16
    return nodes, edges


def conceptual_model():
    """Hand-authored business overview: core concepts + business areas, plain-English links."""
    core = {'ep': 'Equity Partner / Owner', 'prop': 'Property', 'unit': 'Unit',
            'lease': 'Lease', 'res': 'Resident'}
    cx = {'ep': 60, 'prop': 380, 'unit': 720, 'lease': 1060, 'res': 1400}
    nodes = []
    for key, lab in core.items():
        nodes.append({'id': key, 'title': lab, 'tech': '', 'links': [], 'fs': 15, 'x': cx[key], 'y': 300,
                      'w': 250, 'h': 86, 'kind': 'core'})
    topics = [
        ('t_fin', 'Financials', 'prop', 40, 'reports'),
        ('t_mkt', 'Marketing & Leads', 'prop', 580, 'generates'),
        ('t_occ', 'Occupancy & Availability', 'unit', 40, 'tracked by'),
        ('t_mnt', 'Maintenance & Turns', 'unit', 580, 'serviced by'),
        ('t_ren', 'Renewals & Trade-Outs', 'lease', 40, 'produces'),
        ('t_con', 'Concessions', 'lease', 580, 'offers'),
        ('t_del', 'Delinquency & Collections', 'res', 40, 'may incur'),
        ('t_dem', 'Demographics', 'res', 580, 'described by'),
    ]
    edges = []
    for tid, lab, anchor, ty, verb in topics:
        nodes.append({'id': tid, 'title': lab, 'tech': '', 'links': [], 'fs': 13, 'x': cx[anchor], 'y': ty,
                      'w': 250, 'h': 74, 'kind': 'topic'})
        edges.append({'src': anchor, 'tgt': tid, 'label': verb, 'dashed': False})
    edges += [
        {'src': 'ep', 'tgt': 'prop', 'label': 'owns (1 to many)', 'dashed': False},
        {'src': 'prop', 'tgt': 'unit', 'label': 'has (1 to many)', 'dashed': False},
        {'src': 'unit', 'tgt': 'lease', 'label': 'leased over time (1 to many)', 'dashed': False},
        {'src': 'lease', 'tgt': 'res', 'label': 'signed by (1 to many)', 'dashed': False},
    ]
    return nodes, edges


def master_map_model():
    """Whole database on one page: shared dimensions in the center, every area clustered around them."""
    hub = [('PROP', 'dim_info_property', 'Property'), ('UNIT', 'dim_unit', 'Unit'),
           ('RES', 'resident dim', 'Resident'), ('GL', 'dim_income_budget_category', 'GL Account'),
           ('DATE', 'dimdate', 'Calendar')]
    nodes, edges, dim_id = [], [], {}
    cxh, dy = 720, 130
    for tag, lab, disp in hub:
        nid = 'hub_' + tag
        dim_id[tag] = nid
        nodes.append({'id': nid, 'title': disp, 'tech': lab, 'links': [], 'fs': 15,
                      'x': cxh, 'y': dy, 'w': 260, 'h': 74, 'kind': 'dim'})
        dy += 124

    def place(col_x, lst):
        yy = 60
        for dgd in lst:
            tbls = by_diag.get(dgd, [])
            ex = ', '.join(friendly_title(t) for s, t, k, r in tbls[:2])
            cid = f"dom{dgd}"
            nodes.append({'id': cid, 'title': DIAG_NAME[dgd], 'tech': f"{len(tbls)} tables · e.g. {ex}",
                          'links': [], 'fs': 14, 'x': col_x, 'y': yy, 'w': 320, 'h': 84, 'kind': 'topic'})
            yy += 132
            gg = domain_grains.get(dgd, set())
            tags = (['PROP'] if 'Prop' in gg else []) + (['UNIT'] if {'Unit', 'Lease'} & gg else []) \
                + (['RES'] if 'Res' in gg else []) + (['GL'] if 'GL' in gg else [])
            for tg in tags:
                if tg in dim_id:
                    edges.append({'src': cid, 'tgt': dim_id[tg], 'label': GRAIN_EDGE[tg], 'dashed': False})
    place(40, [2, 4, 6, 8, 10])
    place(1080, [3, 5, 7, 9, 11])
    return nodes, edges


# ---------- SVG renderer ----------
def esc(x):
    return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;'))


def sign(v):
    return (v > 0) - (v < 0)


def build_legend(kinds, W):
    """A compact color key drawn in the top band of each diagram (only colors it uses)."""
    order = ['core', 'topic', 'dim', 'fact', 'app', 'hub', 'ext', 'raw', 'bi', 'serve', 'drill']
    entries = [(KIND_LABEL[k], COLOR[k][0], COLOR[k][1]) for k in order if k in kinds]
    if not entries:
        return [], 0
    frags = ['<text x="16" y="34" font-size="22" font-weight="bold" fill="#1C2C4A">Key:</text>']
    x, row, rowH, y0, sw = 98, 0, 42, 10, 24
    for label, fill, stroke in entries:
        item_w = sw + 12 + len(label) * 11.5 + 30
        if x + item_w > W - 16 and x > 98:
            row += 1
            x = 98
        yy = y0 + row * rowH
        frags.append(f'<rect x="{x}" y="{yy}" width="{sw}" height="{sw}" rx="3" fill="{fill}" '
                     f'stroke="{stroke}" stroke-width="1.8"/>')
        frags.append(f'<text x="{x + sw + 10}" y="{yy + sw - 6}" font-size="20" fill="#333">{esc(label)}</text>')
        x += item_w
    return frags, y0 + (row + 1) * rowH + 10


def render_svg(nodes, edges):
    by_id = {n['id']: n for n in nodes}
    W = max((n['x'] + n['w'] for n in nodes), default=400) + 40
    legend_frags, top_pad = build_legend({n['kind'] for n in nodes}, W)
    for n in nodes:                       # shift content down to clear the legend band
        n['y'] += top_pad
    H = max((n['y'] + n['h'] for n in nodes), default=300) + 40
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
           f'font-family="DM Sans, Inter, system-ui, sans-serif">']
    out.append('<defs><marker id="arr" markerWidth="9" markerHeight="9" refX="8" refY="4" '
               'orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#888"/></marker></defs>')
    out.append(f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>')
    out.extend(legend_frags)
    # edges first (under boxes)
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
        lbl = friendly_edge(e['label'])
        if lbl:
            mx, my = (sx + tx) / 2, (sy + ty) / 2
            lw = len(lbl) * 5.7 + 8
            out.append(f'<rect x="{mx - lw/2:.0f}" y="{my - 8:.0f}" width="{lw:.0f}" height="15" rx="3" '
                       f'fill="#ffffff" stroke="#e2e8f0"/>')
            out.append(f'<text x="{mx:.0f}" y="{my + 3:.0f}" font-size="9.5" fill="#33617a" '
                       f'text-anchor="middle">{esc(lbl)}</text>')
        out.append('</g>')
    # boxes
    for n in nodes:
        fill, stroke = COLOR[n['kind']]
        tc, sc, lc = TEXT.get(n['kind'], TEXT_DEFAULT)
        cxm = n['x'] + n['w'] / 2
        dname = esc((n['title'] + ' ' + (n.get('tech') or '')).lower())
        out.append(f'<g class="nd" data-id="{esc(n["id"])}" data-name="{dname}">')
        out.append(f'<rect x="{n["x"]}" y="{n["y"]}" width="{n["w"]}" height="{n["h"]}" rx="6" '
                   f'fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>')
        maxw = n['w'] - 16
        title_fs = n.get('fs', 11)
        lines = [(n['title'], title_fs, 'bold', tc, 0.60)]
        if n.get('tech'):
            lines.append((n['tech'], 7.5, 'normal', sc, 0.52))
        if n.get('links'):
            lines.append(('⇄ ' + ', '.join(n['links']), 8.5, 'normal', lc, 0.56))
        lh = 14
        cy = n['y'] + (n['h'] - len(lines) * lh) / 2 + title_fs
        for txt, fs, fw, col, fac in lines:
            # squeeze any line that would be wider than the box so it can't spill out
            tl = f' textLength="{maxw:.0f}" lengthAdjust="spacingAndGlyphs"' if len(txt) * fs * fac > maxw else ''
            out.append(f'<text x="{cxm:.0f}" y="{cy:.0f}" font-size="{fs}" font-weight="{fw}" '
                       f'fill="{col}" text-anchor="middle"{tl}>{esc(txt)}</text>')
            cy += lh
        out.append('</g>')
    out.append('</svg>')
    return "".join(out), W, H


PAGE_DEFS = [('Big Picture', 'Big Picture — How It All Connects', conceptual_model()),
             ('Master Map', 'Master Map — The Whole Database on One Page', master_map_model()),
             ('Data Flow', 'Data Flow & Lineage (technical view)', lineage_model()),
             ('Shared Tables', '1. ' + DIAG_NAME[1], dims_model())]
for dg in [2, 3, 4, 5, 6, 7, 8]:
    PAGE_DEFS.append((DIAG_NAME[dg], f'{dg}. ' + DIAG_NAME[dg], warehouse_model(dg)))
for dg in [9, 10, 11]:
    PAGE_DEFS.append((DIAG_NAME[dg], f'{dg}. ' + DIAG_NAME[dg], app_model(dg)))

# clear stale SVGs from a previous run
for old in os.listdir(IMG):
    if old.endswith('.svg'):
        os.remove(os.path.join(IMG, old))

svgs = []
for i, (short, title, (nodes, edges)) in enumerate(PAGE_DEFS):
    svg, W, H = render_svg(nodes, edges)
    slug = re.sub(r'[^a-z0-9]+', '-', short.lower()).strip('-')
    with open(os.path.join(IMG, f"{i:02d}_{slug}.svg"), 'w', encoding='utf-8') as f:
        f.write(svg)
    svgs.append((f"sec{i}", title, len(nodes), len(edges), svg, SUMMARIES.get(short, ''), short))

nav = "".join(f'<a href="#{a}">{esc(sh)}</a>' for a, ti, nn, ne, svg, desc, sh in svgs)
STYLE = (
    "@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&display=swap');"
    ":root{--navy:#1C2C4A;--aqua:#59E6F6;--bg:#FDFCFA;--bg2:#F9F8F5;--bdr:#ECEAE5;--bdr2:#D5D3CD;"
    "--t1:#1D1B18;--t2:#6D6A63;--t3:#A8A49D}"
    "*{box-sizing:border-box}"
    "html,body{overflow-x:hidden}"
    "body{font-family:'DM Sans',Inter,system-ui,sans-serif;margin:0;padding:18px 20px 44px;color:var(--t1);"
    "background:var(--bg);font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}"
    ".hd h1{margin:0;color:var(--navy);font-weight:700;font-size:21px;letter-spacing:-.01em}"
    ".hd .sub{margin:6px 0 0;color:var(--t2);max-width:900px;line-height:1.55}"
    ".bar{position:sticky;top:0;z-index:9;background:rgba(253,252,250,.93);backdrop-filter:blur(6px);"
    "border-bottom:1px solid var(--bdr);padding:12px 0 12px;margin:14px 0 4px}"
    "#sb{font-family:inherit;padding:9px 14px;font-size:14px;width:320px;max-width:62%;"
    "border:1px solid var(--bdr2);border-radius:10px;background:#fff;outline:none;color:var(--t1);"
    "transition:border-color .15s,box-shadow .15s}"
    "#sb:focus{border-color:var(--aqua);box-shadow:0 0 0 3px rgba(89,230,246,.25)}"
    "#sc{font-size:12px;color:var(--t3);margin-left:10px}"
    ".jump{margin-top:11px;font-size:12.5px;color:var(--t3);display:flex;flex-wrap:wrap;"
    "align-items:center;gap:5px 16px}"
    ".jump a{color:var(--navy);text-decoration:none;font-weight:600;white-space:nowrap}"
    ".jump a:hover{color:#0e7d92}"
    "section{background:#fff;border:1px solid var(--bdr);border-radius:14px;"
    "box-shadow:0 2px 12px rgba(28,44,74,.05);padding:18px 20px 20px;margin:18px 0;scroll-margin-top:80px}"
    "section h2{margin:0;color:var(--navy);font-weight:700;font-size:18px;border-left:4px solid var(--aqua);"
    "padding-left:12px;line-height:1.25}"
    "section h2 .ct{font-size:12.5px;color:var(--t3);font-weight:500}"
    ".desc{color:var(--t2);line-height:1.55;font-size:13.5px;margin:12px 0 14px;background:var(--bg2);"
    "border:1px solid var(--bdr);border-radius:10px;padding:11px 14px}"
    "svg{width:100%;max-width:100%;height:auto;display:block;background:transparent}"
    "svg .nd,svg .ed{transition:opacity .12s ease}svg .nd{cursor:default}"
    "svg.hot .nd:not(.on){opacity:.12}svg.hot .ed:not(.on){opacity:.05}"
    ".nd.on>rect{stroke-width:3.4}"
    "body.searching .nd:not(.hit){opacity:.15}"
    ".nd.hit>rect{stroke:#e8590c !important;stroke-width:3.8}")
html = ['<!doctype html><html><head><meta charset="utf-8"><title>Olympus Database Map</title>',
        f'<style>{STYLE}</style></head><body>',
        '<div class="hd"><h1>Database Map</h1>'
        '<p class="sub">Boxes are tables (friendly name on top, real database name underneath); lines show '
        'how they connect, labeled in plain language — e.g. <i>“by Unit”</i> means the two are matched on '
        'the same unit. Hover any box to spotlight its connections; search to find a table. Each diagram '
        'carries its own color key.</p></div>',
        '<div class="bar"><input id="sb" type="search" placeholder="Search for a table…" '
        'autocomplete="off"><span id="sc"></span>'
        f'<div class="jump">Jump to: {nav}</div></div>']
for a, ti, nn, ne, svg, desc, sh in svgs:
    desc_html = f'<p class="desc">{esc(desc)}</p>' if desc else ''
    html.append(f'<section id="{a}"><h2>{esc(ti)} '
                f'<span class="ct">· {nn} boxes, {ne} links</span></h2>'
                f'{desc_html}{svg}</section>')
html.append(
    '<script>(function(){'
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
    'var sb=document.getElementById("sb"),sc=document.getElementById("sc");'
    'sb.addEventListener("input",function(){var q=sb.value.trim().toLowerCase(),'
    'all=[].slice.call(document.querySelectorAll(".nd"));'
    'if(!q){document.body.classList.remove("searching");sc.textContent="";'
    'all.forEach(function(n){n.classList.remove("hit");});return;}'
    'document.body.classList.add("searching");var first=null,c=0;'
    'all.forEach(function(n){if(n.getAttribute("data-name").indexOf(q)>=0){n.classList.add("hit");c++;'
    'if(!first)first=n;}else n.classList.remove("hit");});'
    'sc.textContent=c+" match"+(c===1?"":"es");'
    'if(first)first.closest("section").scrollIntoView({behavior:"smooth",block:"start"});});'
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
for a, ti, nn, ne, _, _d, _s in svgs:
    print(f"  {ti:<45} {nn} boxes, {ne} links")
