# -*- coding: utf-8 -*-
"""Generate database documentation artifacts (inventory TSV + draw.io build sheets).

Reads the live analytics + web_ai schemas and emits:
  docs/db-diagrams/01_inventory.tsv         one row per LIVE relation
  docs/db-diagrams/02_archive_excluded.tsv  backup/scratch relations (excluded from diagrams)
  docs/db-diagrams/03_build_sheets.md       per-diagram nodes + edges (join keys / FKs) for draw.io
"""
import os, re, json
import psycopg2
from collections import defaultdict, Counter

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
  CASE c.relkind WHEN 'r' THEN 'table' WHEN 'v' THEN 'view' WHEN 'm' THEN 'matview'
                 WHEN 'p' THEN 'parttable' WHEN 'f' THEN 'foreign' ELSE c.relkind::text END,
  COALESCE(s.n_live_tup, 0)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
WHERE n.nspname IN ('analytics','web_ai') AND c.relkind IN ('r','v','m','p','f')
ORDER BY 1, 2;""")
rels = cur.fetchall()

cur.execute("""SELECT table_schema, table_name, column_name FROM information_schema.columns
WHERE table_schema IN ('analytics','web_ai') ORDER BY 1,2,ordinal_position;""")
cols = defaultdict(list)
for s, t, c in cur.fetchall():
    cols[(s, t)].append(c)

cur.execute("""
SELECT tc.table_schema, tc.table_name, kcu.column_name,
       ccu.table_schema, ccu.table_name, ccu.column_name
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
JOIN information_schema.constraint_column_usage ccu
  ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema IN ('analytics','web_ai')
ORDER BY 1, 2, 3;""")
fks = cur.fetchall()
conn.close()

JUNK = re.compile(
    r'(_bkp|_bak|_sav|_savepoint|_old$|_test$|_test_|^test_|_check$|_cdc$|_16_01|_03_19'
    r'|_24_03|_27_02|_5_06|_12_may|_20260316|sav_2025|sav_2026|_2025_\d|_2026_\d'
    r'|_not_used|^temp_|^testtable|_history_fiscal_end|_new$)', re.I)


def is_junk(t):
    return bool(JUNK.search(t))


def grain(clist):
    cl = [c.lower() for c in clist]
    def H(*ts):
        return any(any(t in c for c in cl) for t in ts)
    g = []
    if H('property_number', 'property_code', 'onsiteid', 'onesiteid', 'property_id',
         'property_name', 'entity_id', 'yardi_id'):
        g.append('Property')
    if H('site_id_property_unit_number', 'unit_number', 'unit_code'):
        g.append('Unit')
    if H('resident_member_id', 'resident_id', 'household', 'tenant'):
        g.append('Resident')
    if H('lease_id', 'leaseid', 'lease_number', 'scheduledleaseend', 'lease_start', 'lease_end'):
        g.append('Lease')
    if H('account_code', 'chart_of_accounts', 'gl_account', 'category_id', 'category_code'):
        g.append('GL')
    if H('snapshot', 'insert_date', 'date_key', 'transaction_date', 'as_of', 'fiscal') or 'month' in cl:
        g.append('Date')
    return g


DIAG_NAME = {0: 'Lineage & Reporting Rollups', 1: 'Conformed Dimensions (Bus Matrix)',
             2: 'Finance/GL', 3: 'Leasing & Renewals', 4: 'Occupancy & Availability',
             5: 'Maintenance & Turns', 6: 'Collections/Delinquency', 7: 'Marketing & Leads',
             8: 'Resident & Demographics', 9: 'Auth/RBAC & Access', 10: 'Expense Management',
             11: 'Olly / Daily Focus / Site Visits / Ops'}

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
        return DIAG_NAME[APP[t]], APP[t]
    if t in DIMS:
        return 'Conformed Dimension', 1
    n = t.lower()
    for name, dg, kws in DOMAIN_KW:
        if any(k in n for k in kws):
            return name, dg
    return 'Reporting Rollups/Other', 0


def base(t):
    b = t.lower()
    b = re.sub(r'^(vw_bi_|vw_|olympus_)', '', b)
    b = re.sub(r'(_snapshot|_v2|_updated.*|_base|_parent_.*|_sub_.*|_card_base|_drill_through.*'
               r'|_hist|_history|_month_end|_monthly|_weekly|_quarterly|_yearly)$', '', b)
    b = re.sub(r'^(fact_|dim_)', '', b)
    return b


live = [(s, t, k, r) for (s, t, k, r) in rels if not is_junk(t)]
archive = [(s, t, k, r) for (s, t, k, r) in rels if is_junk(t)]

# ---------- 01 inventory ----------
with open(os.path.join(OUT, '01_inventory.tsv'), 'w', encoding='utf-8') as f:
    f.write("Schema\tTable\tType\tDomain\tDiagram #\tGrain\tApprox Rows\tLineage Group\n")
    for s, t, k, r in sorted(live, key=lambda x: (classify(x[1])[1], x[0], x[1])):
        dom, dg = classify(t)
        g = ",".join(grain(cols[(s, t)])) or '-'
        f.write(f"{s}\t{t}\t{k}\t{dom}\t{dg}\t{g}\t{r}\t{base(t)}\n")

with open(os.path.join(OUT, '02_archive_excluded.tsv'), 'w', encoding='utf-8') as f:
    f.write("Schema\tTable\tType\tApprox Rows\tReason\n")
    for s, t, k, r in sorted(archive):
        f.write(f"{s}\t{t}\t{k}\t{r}\tbackup/scratch/dated snapshot\n")

# ---------- 03 build sheets ----------
# conformed dimensions and the column tokens that point a fact at them
CONFORMED = [
    ('dim_info_property (Property)', ['property_number', 'property_code', 'onsiteid', 'onesiteid',
                                      'property_name', 'entity_id', 'yardi_id'], 'PROP'),
    ('dim_unit (Unit)', ['site_id_property_unit_number', 'unit_number'], 'UNIT'),
    ('resident dim (Resident)', ['resident_member_id', 'resident_id', 'household_name'], 'RES'),
    ('dim_income_budget_category (GL)', ['account_code', 'chart_of_accounts', 'category_code',
                                         'category_id', 'gl_account'], 'GL'),
    ('dimdate (Date)', ['snapshot_date', 'date_key', 'transaction_date', 'fiscal_month'], 'DATE'),
]


def fact_edges(s, t):
    cl = [c.lower() for c in cols[(s, t)]]
    out = []
    for dimname, toks, _tag in CONFORMED:
        hit = next((c for c in cl for tk in toks if tk in c), None)
        if hit:
            out.append((dimname, hit))
    return out


by_diag = defaultdict(list)
for s, t, k, r in live:
    by_diag[classify(t)[1]].append((s, t, k, r))

fk_by_diag = defaultdict(list)
for fs, ft, fc, ts_, tt, tc in fks:
    dg = classify(ft)[1]
    fk_by_diag[dg].append((f"{fs}.{ft}.{fc}", f"{ts_}.{tt}.{tc}"))

lin = defaultdict(list)
for s, t, k, r in live:
    lin[base(t)].append((s, t, k))

md = []
md.append("# Database Diagram Build Sheets\n")
md.append("_Auto-generated by `Scripts/build_db_docs.py`. Each section = one draw.io / Lucidchart "
          "diagram: the **nodes** to drop on the canvas and the **edges** to connect them. "
          "Edge labels are the join key (warehouse) or the real FK column (app)._\n")
md.append("\n## Conformed spine (reuse on every warehouse diagram 2-8)\n")
md.append("| Dimension | Join key(s) facts use |\n|---|---|\n")
for dimname, toks, _ in CONFORMED:
    md.append(f"| {dimname} | `" + "`, `".join(toks[:4]) + "` |\n")

WAREHOUSE = [1, 2, 3, 4, 5, 6, 7, 8]
APP_DIAGS = [9, 10, 11]
ORDER = [0] + WAREHOUSE + APP_DIAGS

for dg in ORDER:
    md.append(f"\n---\n\n## Diagram {dg} — {DIAG_NAME[dg]}\n")
    nodes = sorted(by_diag.get(dg, []))
    md.append(f"\n**Nodes ({len(nodes)}):**\n\n| Schema.Table | Type | Grain | Rows |\n|---|---|---|---|\n")
    for s, t, k, r in nodes:
        g = ",".join(grain(cols[(s, t)])) or '-'
        md.append(f"| {s}.{t} | {k} | {g} | {r:,} |\n")

    if dg in WAREHOUSE and dg != 1:
        md.append("\n**Edges (fact → conformed dimension, label = join key):**\n\n")
        md.append("| From (fact) | Join key | To (dimension) |\n|---|---|---|\n")
        any_edge = False
        for s, t, k, r in nodes:
            for dimname, joinkey in fact_edges(s, t):
                md.append(f"| {s}.{t} | `{joinkey}` | {dimname} |\n")
                any_edge = True
        if not any_edge:
            md.append("| _(no conformed-key columns detected — verify manually)_ | | |\n")

    if dg in APP_DIAGS:
        md.append("\n**Edges (real foreign keys):**\n\n| From (FK) | To (PK) |\n|---|---|\n")
        for a, b in sorted(set(fk_by_diag.get(dg, []))):
            md.append(f"| {a} | {b} |\n")
        if not fk_by_diag.get(dg):
            md.append("| _(no FKs — link manually by user_id / id)_ | |\n")

# lineage diagram 0 extra: lineage chains
md.append("\n---\n\n## Diagram 0 addendum — Lineage chains (same base name across layers)\n")
md.append("_Shows the raw → BI → serving → drill-through pipeline. Only groups with 2+ relations._\n\n")
md.append("| Lineage group | Relations (ordered raw → serving) |\n|---|---|\n")
def layer_rank(s, t):
    if s == 'analytics' and not t.startswith('vw'):
        return 0
    if s == 'analytics' and t.startswith('vw'):
        return 1
    if s == 'web_ai' and 'drill' not in t:
        return 2
    return 3
for g in sorted(lin):
    members = lin[g]
    if len(members) < 2:
        continue
    chain = " → ".join(f"{s}.{t}" for s, t, k in sorted(members, key=lambda m: layer_rank(m[0], m[1])))
    md.append(f"| {g} | {chain} |\n")

with open(os.path.join(OUT, '03_build_sheets.md'), 'w', encoding='utf-8') as f:
    f.write("".join(md))

# ---------- console summary ----------
print(f"01_inventory.tsv         {len(live)} live relations")
print(f"02_archive_excluded.tsv  {len(archive)} excluded relations")
print(f"03_build_sheets.md       {sum(len(v) for v in by_diag.values())} nodes across {len(by_diag)} diagrams")
cnt = Counter(classify(t)[1] for s, t, k, r in live)
print("\nLive relations per diagram:")
for d in sorted(cnt):
    print(f"  {d:>2}  {DIAG_NAME[d]:<42} {cnt[d]}")
print(f"\nTotal FKs mapped: {len(fks)}")
