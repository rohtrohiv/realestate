"""One-time script to import JPM card transaction CSV into analytics.dim_card_transaction
and refresh the web_ai.card_transactions materialized view."""
import csv, os, sys, django
from datetime import datetime

os.environ['DJANGO_SETTINGS_MODULE'] = 'olympusproperty.settings'
django.setup()
from django.db import connection

CSV_PATH = r'Z:\BI_Reports\JPM_Data\Current\20260413011619208-14030386030-Transaction_Detail_-_CSV_-_NP_Scheduled_1_10_26.csv'

DB_COLS = [
    'transaction_id','transaction_date','post_date','transaction_amount','merchant_surcharge',
    'account_number','cardholder_last_name','cardholder_first_name','cardholder_middle_initial',
    'central_bill_account','billed_to_account','diversion_account','parent_merchant_name',
    'merchant_name','original_merchant_name','mcc','mcc_description','merchant_type',
    'merchant_address_1','merchant_address_2','merchant_city','merchant_state_province',
    'merchant_country','merchant_postal_code','transaction_code','transaction_code_reason_code',
    'sales_tax','settled_currency','original_currency','original_amount','exchange_rate',
    'item_description','item_unit_price_amount','item_quantity','item_detail_tax_amount',
    'line_item_total','chart_of_accounts','indicator_1099','socio_economic_indicator_1',
    'socio_economic_indicator_2','coa_segment_value_1','coa_segment_value_2','coa_segment_value_3',
    'coa_segment_value_4','coa_segment_value_5','coa_segment_value_6','coa_segment_value_7',
    'coa_segment_value_8','coa_segment_value_9','coa_segment_value_10','hierarchy_id',
    'hierarchy_description','reference_number','transaction_convenience_check_number',
    'transaction_authorization_number','customer_code','transaction_type','dispute_indicator',
    'dispute_status','transaction_export_status_code','transaction_approval_status',
    'approval_indicator_1','transaction_approver_name_1','approval_indicator_2',
    'transaction_approver_name_2','approval_indicator_3','transaction_approver_name_3',
    'approval_indicator_4','transaction_approver_name_4','approval_indicator_5',
    'transaction_approver_name_5','custom_field_value_1','custom_field_value_2',
    'custom_field_value_3','custom_field_value_4','custom_field_value_5','custom_field_value_6',
    'custom_field_value_7','custom_field_value_8','custom_field_value_9','custom_field_value_10',
    'transaction_notes','order_id','order_status','requestor',
]

# CSV header -> DB column manual mapping
MANUAL_MAP = {
    'Transaction ID': 'transaction_id', 'Transaction Date': 'transaction_date',
    'Post Date': 'post_date', 'Transaction Amount': 'transaction_amount',
    'Merchant Surcharge': 'merchant_surcharge', 'Account Number': 'account_number',
    'Cardholder Last Name': 'cardholder_last_name', 'Cardholder First Name': 'cardholder_first_name',
    'Cardholder Middle Initial': 'cardholder_middle_initial',
    'Central Bill Account': 'central_bill_account', 'Billed To Account': 'billed_to_account',
    'Diversion Account': 'diversion_account', 'Parent Merchant Name': 'parent_merchant_name',
    'Merchant Name': 'merchant_name', 'Original Merchant Name': 'original_merchant_name',
    'MCC': 'mcc', 'MCC Description': 'mcc_description', 'Merchant Type': 'merchant_type',
    'Merchant Address 1': 'merchant_address_1', 'Merchant Address 2': 'merchant_address_2',
    'Merchant City': 'merchant_city', 'Merchant State/Province': 'merchant_state_province',
    'Merchant Country': 'merchant_country', 'Merchant Postal Code': 'merchant_postal_code',
    'Transaction Code': 'transaction_code', 'Transaction Code Reason Code': 'transaction_code_reason_code',
    'Sales Tax': 'sales_tax', 'Settled Currency': 'settled_currency',
    'Original Currency': 'original_currency', 'Original Amount': 'original_amount',
    'Exchange Rate': 'exchange_rate', 'Item Description': 'item_description',
    'Item Unit Price Amount': 'item_unit_price_amount', 'Item Quantity': 'item_quantity',
    'Item Detail Tax Amount': 'item_detail_tax_amount', 'Line Item Total': 'line_item_total',
    'Chart of Accounts': 'chart_of_accounts', '1099 Indicator': 'indicator_1099',
    'Socio-Economic Indicator 1': 'socio_economic_indicator_1',
    'Socio-Economic Indicator 2': 'socio_economic_indicator_2',
    'Hierarchy ID': 'hierarchy_id', 'Hierarchy Description': 'hierarchy_description',
    'Reference Number': 'reference_number',
    'Transaction Convenience Check Number': 'transaction_convenience_check_number',
    'Transaction Authorization Number': 'transaction_authorization_number',
    'Customer Code': 'customer_code', 'Transaction Type': 'transaction_type',
    'Dispute Indicator': 'dispute_indicator', 'Dispute Status': 'dispute_status',
    'Transaction Export Status Code': 'transaction_export_status_code',
    'Transaction Approval Status': 'transaction_approval_status',
    'Approval Indicator 1': 'approval_indicator_1', 'Transaction Approver Name 1': 'transaction_approver_name_1',
    'Approval Indicator 2': 'approval_indicator_2', 'Transaction Approver Name 2': 'transaction_approver_name_2',
    'Approval Indicator 3': 'approval_indicator_3', 'Transaction Approver Name 3': 'transaction_approver_name_3',
    'Approval Indicator 4': 'approval_indicator_4', 'Transaction Approver Name 4': 'transaction_approver_name_4',
    'Approval Indicator 5': 'approval_indicator_5', 'Transaction Approver Name 5': 'transaction_approver_name_5',
    'Custom Field Value 1': 'custom_field_value_1', 'Custom Field Value 2': 'custom_field_value_2',
    'Custom Field Value 3': 'custom_field_value_3', 'Custom Field Value 4': 'custom_field_value_4',
    'Custom Field Value 5': 'custom_field_value_5', 'Custom Field Value 6': 'custom_field_value_6',
    'Custom Field Value 7': 'custom_field_value_7', 'Custom Field Value 8': 'custom_field_value_8',
    'Custom Field Value 9': 'custom_field_value_9', 'Custom Field Value 10': 'custom_field_value_10',
    'Transaction Notes': 'transaction_notes', 'Order ID': 'order_id',
    'Order Status': 'order_status', 'Requestor': 'requestor',
}
# COA segment values have varying spacing in CSV
for i in range(1, 11):
    sp = ' ' if i == 8 else ''
    MANUAL_MAP[f'Transaction Item COA Segment Value{sp} {i}'] = f'coa_segment_value_{i}'

DATE_COLS = {'transaction_date', 'post_date'}
NUMERIC_COLS = {'transaction_amount', 'merchant_surcharge', 'sales_tax', 'original_amount',
                'exchange_rate', 'item_unit_price_amount', 'item_detail_tax_amount',
                'line_item_total', 'mcc'}
INT_COLS = {'item_quantity'}

# Read CSV and build index map
with open(CSV_PATH, 'r', encoding='utf-8-sig') as f:
    reader = csv.reader(f)
    csv_header = [h.strip() for h in next(reader)]

csv_to_db = {}
for i, h in enumerate(csv_header):
    db_col = MANUAL_MAP.get(h)
    if db_col and db_col in DB_COLS:
        csv_to_db[i] = DB_COLS.index(db_col)

print(f'Mapped {len(csv_to_db)} of {len(csv_header)} CSV columns')

# Parse rows
batch = []
total = 0
with open(CSV_PATH, 'r', encoding='utf-8-sig') as f:
    reader = csv.reader(f)
    next(reader)
    for row in reader:
        vals = [None] * len(DB_COLS)
        for csv_idx, db_idx in csv_to_db.items():
            v = row[csv_idx].strip() if csv_idx < len(row) else ''
            col = DB_COLS[db_idx]
            if not v:
                vals[db_idx] = None
            elif col in DATE_COLS:
                try:
                    vals[db_idx] = datetime.strptime(v, '%m/%d/%Y').date()
                except ValueError:
                    vals[db_idx] = None
            elif col in NUMERIC_COLS:
                try:
                    vals[db_idx] = float(v.replace(',', ''))
                except ValueError:
                    vals[db_idx] = None
            elif col in INT_COLS:
                try:
                    vals[db_idx] = int(float(v))
                except ValueError:
                    vals[db_idx] = None
            else:
                vals[db_idx] = v
        batch.append(tuple(vals + [datetime.now()]))
        total += 1

print(f'Parsed {total} rows')

# Insert with ON CONFLICT DO NOTHING (upsert by transaction_id)
col_list = ','.join(DB_COLS + ['load_timestamp'])
placeholders = ','.join(['%s'] * (len(DB_COLS) + 1))
sql = f'INSERT INTO analytics.dim_card_transaction ({col_list}) VALUES ({placeholders})'

# Truncate and reload (full replace)
with connection.cursor() as cur:
    cur.execute('TRUNCATE TABLE analytics.dim_card_transaction')
    print('Truncated analytics.dim_card_transaction')

CHUNK = 500
inserted = 0
with connection.cursor() as cur:
    for i in range(0, len(batch), CHUNK):
        chunk = batch[i:i+CHUNK]
        cur.executemany(sql, chunk)
        inserted += len(chunk)
        if inserted % 2000 == 0:
            print(f'  ...{inserted}/{total}')

print(f'Inserted {inserted} rows')

# Refresh materialized view
print('Refreshing materialized view...')
with connection.cursor() as cur:
    cur.execute('REFRESH MATERIALIZED VIEW web_ai.card_transactions')
    cur.execute('SELECT COUNT(*), MAX(transaction_date) FROM web_ai.card_transactions')
    r = cur.fetchone()
    print(f'Done! card_transactions: {r[0]} rows, latest date: {r[1]}')
