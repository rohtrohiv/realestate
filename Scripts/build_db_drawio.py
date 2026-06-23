# -*- coding: utf-8 -*-
"""Generate a multi-page draw.io (.drawio) file from the live analytics + web_ai schemas.

Output: docs/db-diagrams/olympus-db-diagrams.drawio  (12 pages, one per diagram)

Open it directly at https://app.diagrams.net or the draw.io desktop / VS Code extension.
Each warehouse page is a star: conformed dimensions (green) in the center, facts (blue)
around them, edges labeled with the join key. App pages show real FK edges labeled with
the FK column. Re-run after build_db_docs.py whenever the schema changes.

Tip: in draw.io, select all (Ctrl+A) then Arrange -> Layout -> (Organic / Tree) to
auto-prettify any page.
"""
import os
import re
import psycopg2
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'docs', 'db-diagrams')
os.makedirs(OUT, exist_ok=True)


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

# ---- shared classification (mirrors build_db_docs.py) ----
JUNK = re.compile(r'(_bkp|_bak|_sav|_savepoint|_old$|_test$|_test_|^test_|_check$|_cdc$|_16_01|_03_19'
                  r'|_24_03|_27_02|_5_06|_12_may|_20260316|sav_2025|sav_2026|_2025_\d|_2026_\d'
                  r'|_not_used|^temp_|^testtable|_history_fiscal_end|_new$)', re.I)

DIAG_NAME = {0: 'Lineage & Rollups', 1: 'Conformed Dimensions', 2: 'Finance-GL', 3: 'Leasing & Renewals',
             4: 'Occupancy & Availability', 5: 'Maintenance & Turns', 6: 'Collections-Delinquency',
             7: 'Marketing & Leads', 8: 'Resident & Demographics', 9: 'Auth-RBAC & Access',
             10: 'Expense Management', 11: 'Olly-DailyFocus-SiteVisit-Ops'}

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


# conformed dims for star edges: (tag, dim box label, token list)
CONFORMED = [
    ('PROP', 'dim_info_property\n(Property)', ['property_number', 'property_code', 'onsiteid', 'onesiteid',
                                              'property_name', 'entity_id', 'yardi_id']),
    ('UNIT', 'dim_unit\n(Unit)', ['site_id_property_unit_number', 'unit_number']),
    ('RES', 'resident dim\n(Resident)', ['resident_member_id', 'resident_id', 'household_name']),
    ('GL', 'dim_income_budget_category\n(GL)', ['account_code', 'chart_of_accounts', 'category_code',
                                                'category_id', 'gl_account']),
    ('DATE', 'dimdate\n(Date)', ['snapshot_date', 'date_key', 'transaction_date', 'fiscal_month']),
]


def fact_edges(s, t):
    cl = [c.lower() for c in cols[(s, t)]]
    out = []
    for tag, _label, toks in CONFORMED:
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

# ---- XML helpers ----
def esc(x):
    return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;').replace('\n', '&#10;'))


def node(nid, label, x, y, w, h, fill, stroke, bold=False):
    fs = 'fontStyle=1;' if bold else ''
    style = f'rounded=0;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};{fs}fontSize=10;'
    return (f'<mxCell id="{esc(nid)}" value="{esc(label)}" style="{style}" vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')


def edge(eid, src, tgt, label, dashed=False):
    d = 'dashed=1;' if dashed else ''
    style = (f'edgeStyle=entityRelationEdgeStyle;rounded=0;html=1;endArrow=open;{d}'
             f'fontSize=9;fontColor=#555555;')
    return (f'<mxCell id="{esc(eid)}" value="{esc(label)}" style="{style}" edge="1" parent="1" '
            f'source="{esc(src)}" target="{esc(tgt)}"><mxGeometry relative="1" as="geometry"/></mxCell>')


FACT_FILL, FACT_STK = '#dae8fc', '#6c8ebf'
DIM_FILL, DIM_STK = '#d5e8d4', '#82b366'
APP_FILL, APP_STK = '#ffe6cc', '#d79b00'
HUB_FILL, HUB_STK = '#f8cecc', '#b85450'
EXT_FILL, EXT_STK = '#f5f5f5', '#999999'
LIN_FILL = {'raw': '#e1d5e7', 'bi': '#d5e8d4', 'serve': '#dae8fc', 'drill': '#ffe6cc'}
LIN_STK = {'raw': '#9673a6', 'bi': '#82b366', 'serve': '#6c8ebf', 'drill': '#d79b00'}


def label_for(s, t, k):
    g = ",".join(grain(cols[(s, t)]))
    sub = f"{s} · {k}" + (f" · {g}" if g else "")
    return f"{t}\n{sub}"


def warehouse_page(dg):
    cells = []
    facts = sorted(by_diag.get(dg, []))
    # which dims are referenced
    used = set()
    for s, t, k, r in facts:
        for tag, _ in fact_edges(s, t):
            used.add(tag)
    dim_id = {}
    cx = 540
    dy = 60
    for tag, dlabel, _ in CONFORMED:
        if tag not in used:
            continue
        nid = f"d{dg}_dim_{tag}"
        dim_id[tag] = nid
        cells.append(node(nid, dlabel, cx, dy, 220, 60, DIM_FILL, DIM_STK, bold=True))
        dy += 110
    # facts left/right
    left_y = right_y = 40
    eid = 0
    for i, (s, t, k, r) in enumerate(facts):
        nid = f"d{dg}_f{i}"
        if i % 2 == 0:
            x, y = 40, left_y
            left_y += 78
        else:
            x, y = 880, right_y
            right_y += 78
        cells.append(node(nid, label_for(s, t, k), x, y, 250, 58, FACT_FILL, FACT_STK))
        for tag, joincol in fact_edges(s, t):
            if tag in dim_id:
                cells.append(edge(f"d{dg}_e{eid}", nid, dim_id[tag], joincol))
                eid += 1
    return cells


def app_page(dg):
    cells = []
    own = sorted(by_diag.get(dg, []))
    own_names = {(s, t) for s, t, k, r in own}
    # FK targets referenced but not on this page -> external boxes
    ext = set()
    page_fks = []
    for fs, ft, fc, ts_, tt, tc in fks:
        if classify(ft) == dg:
            page_fks.append((fs, ft, fc, ts_, tt, tc))
            if (ts_, tt) not in own_names:
                ext.add((ts_, tt))
    nid_of = {}
    # grid layout
    cols_n = 4
    x0, y0, dx, dy = 40, 40, 270, 96
    i = 0
    for s, t, k, r in own:
        nid = f"d{dg}_n{i}"
        nid_of[(s, t)] = nid
        x = x0 + (i % cols_n) * dx
        y = y0 + (i // cols_n) * dy
        hub = (t in ('auth_user', 'expense_report', 'expense'))
        cells.append(node(nid, label_for(s, t, k), x, y, 230, 56,
                          HUB_FILL if hub else APP_FILL, HUB_STK if hub else APP_STK, bold=hub))
        i += 1
    base_rows = (len(own) + cols_n - 1) // cols_n
    j = 0
    for s, t in sorted(ext):
        nid = f"d{dg}_x{j}"
        nid_of[(s, t)] = nid
        x = x0 + (j % cols_n) * dx
        y = y0 + (base_rows + 1) * dy + (j // cols_n) * dy
        cells.append(node(nid, f"{t}\n{s} (external)", x, y, 230, 56, EXT_FILL, EXT_STK))
        j += 1
    eid = 0
    for fs, ft, fc, ts_, tt, tc in page_fks:
        a = nid_of.get((fs, ft))
        b = nid_of.get((ts_, tt))
        if a and b:
            cells.append(edge(f"d{dg}_fe{eid}", a, b, fc))
            eid += 1
    return cells


def dims_page():
    cells = []
    nodes = sorted(by_diag.get(1, []))
    cols_n = 4
    x0, y0, dx, dy = 40, 40, 280, 90
    for i, (s, t, k, r) in enumerate(nodes):
        x = x0 + (i % cols_n) * dx
        y = y0 + (i // cols_n) * dy
        cells.append(node(f"d1_n{i}", label_for(s, t, k), x, y, 240, 58, DIM_FILL, DIM_STK, bold=True))
    return cells


def lineage_page():
    cells = []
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

    def layer(s, t):
        rk = rank(s, t)
        return ['raw', 'bi', 'serve', 'drill'][rk]

    y = 40
    nidx = 0
    for g in sorted(groups):
        members = sorted(groups[g], key=lambda m: rank(m[0], m[1]))
        if len(members) < 2:
            continue
        prev = None
        for col, (s, t, k, r) in enumerate(members):
            nid = f"d0_n{nidx}"
            nidx += 1
            lay = layer(s, t)
            cells.append(node(nid, f"{s}.{t}", 40 + col * 290, y, 270, 50,
                              LIN_FILL[lay], LIN_STK[lay]))
            if prev:
                cells.append(edge(f"d0_e{nidx}", prev, nid, "", dashed=True))
            prev = nid
        y += 78
    return cells


PAGES = []
PAGES.append(('0 ' + DIAG_NAME[0], lineage_page()))
PAGES.append(('1 ' + DIAG_NAME[1], dims_page()))
for dg in [2, 3, 4, 5, 6, 7, 8]:
    PAGES.append((f'{dg} ' + DIAG_NAME[dg], warehouse_page(dg)))
for dg in [9, 10, 11]:
    PAGES.append((f'{dg} ' + DIAG_NAME[dg], app_page(dg)))

xml = ['<mxfile host="app.diagrams.net">']
for name, cells in PAGES:
    body = '<mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(cells)
    xml.append(f'<diagram name="{esc(name)}">'
               f'<mxGraphModel dx="1400" dy="900" grid="1" gridSize="10" guides="1" '
               f'tooltips="1" connect="1" arrows="1" fold="1" page="1" pageWidth="1654" '
               f'pageHeight="1169" math="0" shadow="0"><root>{body}</root></mxGraphModel></diagram>')
xml.append('</mxfile>')

path = os.path.join(OUT, 'olympus-db-diagrams.drawio')
with open(path, 'w', encoding='utf-8') as f:
    f.write("".join(xml))

print(f"Wrote {path}")
for name, cells in PAGES:
    n_nodes = sum(1 for c in cells if 'vertex="1"' in c)
    n_edges = sum(1 for c in cells if 'edge="1"' in c)
    print(f"  page '{name}': {n_nodes} boxes, {n_edges} edges")
