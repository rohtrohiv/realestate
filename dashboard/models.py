from django.conf import settings
from django.db import models



class PropertyMaster(models.Model):
	property_number = models.IntegerField(primary_key=True)
	property_name = models.TextField(blank=True, null=True)

	class Meta:
		db_table = '"web_ai"."property_master"'


class ProcessRun(models.Model):
	"""One row per execution of a tracked daily process (import / refresh / send / …).

	Written best-effort by the standalone ``process_tracker`` helper (psycopg2, no
	Django — runs on the Z:\\app\\scheduler host) and by in-Django runs; read by the
	ETL monitor's "Daily Processes" section. Tracking never blocks the underlying
	process, so a row may briefly stay in ``running`` if a process is killed.
	"""
	STATUS_RUNNING = 'running'
	STATUS_SUCCESS = 'success'
	STATUS_PARTIAL = 'partial'
	STATUS_FAILED = 'failed'

	process_name = models.CharField(max_length=120)
	process_group = models.CharField(max_length=60, blank=True, null=True)
	status = models.CharField(max_length=20)  # running | success | partial | failed
	started_at = models.DateTimeField()
	finished_at = models.DateTimeField(blank=True, null=True)
	duration_secs = models.FloatField(blank=True, null=True)
	rows_affected = models.BigIntegerField(blank=True, null=True)
	exit_code = models.IntegerField(blank=True, null=True)
	triggered_by = models.CharField(max_length=60, blank=True, null=True)
	host = models.CharField(max_length=120, blank=True, null=True)
	error_message = models.TextField(blank=True, null=True)
	log_tail = models.TextField(blank=True, null=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		db_table = '"web_ai"."process_run"'
		indexes = [
			models.Index(fields=['process_name', '-started_at'], name='process_run_name_started_idx'),
			models.Index(fields=['-started_at'], name='process_run_started_idx'),
		]



class OlympusLeaseTrendAnalysis(models.Model):
	"""Unmanaged model for web_ai.olympus_lease_trend_analysis.

	Switched from public schema to web_ai schema (March 2026).
	DB column renames (Python field names kept for backward-compat):
	  - property_number → property_code  (db_column='property_code')
	  - property_name   → community_name (db_column='community_name')
	  - investor        → equity_partner (db_column='equity_partner')
	"""
	snapshotdate = models.DateField(db_column='snapshot_date')
	property_number = models.IntegerField(db_column='property_code')
	property_name = models.CharField(max_length=255, blank=True, null=True, db_column='community_name')
	investor = models.CharField(max_length=100, blank=True, null=True, db_column='equity_partner')
	regional_area_manager = models.CharField(max_length=100, blank=True, null=True)
	regional_director = models.CharField(max_length=100, blank=True, null=True)
	business_manager = models.CharField(max_length=100, blank=True, null=True)
	senior_regional = models.CharField(max_length=100, blank=True, null=True)
	asst_manager = models.CharField(max_length=100, blank=True, null=True)
	total_units = models.IntegerField(blank=True, null=True)
	occupied_units = models.IntegerField(blank=True, null=True)
	percentage_occupacy = models.FloatField(blank=True, null=True)
	total_move_ins = models.IntegerField(blank=True, null=True)
	total_move_outs = models.IntegerField(blank=True, null=True)
	avg_amount_per_sqft = models.FloatField(blank=True, null=True)
	average_rent_move_ins = models.FloatField(blank=True, null=True)
	average_rent_move_outs = models.FloatField(blank=True, null=True)
	effective_rent = models.FloatField(blank=True, null=True)
	market_rent = models.FloatField(blank=True, null=True)
	eff_rent_modified_date = models.DateTimeField(blank=True, null=True)
	visit = models.IntegerField(blank=True, null=True)
	applications = models.IntegerField(blank=True, null=True)
	cancelled = models.IntegerField(blank=True, null=True)
	denied = models.IntegerField(blank=True, null=True)
	vacant_pre_leased = models.IntegerField(blank=True, null=True)
	occupied_pre_leased = models.IntegerField(blank=True, null=True)
	ntv = models.IntegerField(db_column='NTV', blank=True, null=True)
	make_ready = models.IntegerField(blank=True, null=True)
	mtm = models.IntegerField(db_column='MTM', blank=True, null=True)
	current_month_expiring = models.IntegerField(blank=True, null=True)
	next_month_expiring = models.IntegerField(blank=True, null=True)
	month_after_next_expiring = models.IntegerField(blank=True, null=True)
	tbd_90_days = models.IntegerField(blank=True, null=True)
	down = models.IntegerField(blank=True, null=True)
	vacant_units_without_down_admin = models.IntegerField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."olympus_lease_trend_analysis"'
		unique_together = (('snapshotdate', 'property_number'),)


class LeaseTrendSummary(models.Model):
	"""Unmanaged model backed by a materialized view `web_ai.lease_trend_summary`.

	One row per property per year (or per property-year bucket). Fields mirror the
	aggregates used by the dashboard service.

	DB column renames (Python field names kept for backward-compat):
	  - property_number → property_code  (db_column='property_code')
	  - property_name   → community_name (db_column='community_name')
	  - investor        → equity_partner (db_column='equity_partner')
	"""
	property_number = models.IntegerField(db_column='property_code')
	property_name = models.CharField(max_length=255, blank=True, null=True, db_column='community_name')
	year = models.IntegerField()
	snapshotdate = models.DateField(blank=True, null=True)
	effective_rent = models.FloatField(blank=True, null=True)
	market_rent = models.FloatField(blank=True, null=True)
	occupied_units = models.IntegerField(blank=True, null=True)
	total_units = models.IntegerField(blank=True, null=True)
	percentage_occupacy = models.FloatField(blank=True, null=True)
	investor = models.CharField(max_length=255, blank=True, null=True, db_column='equity_partner')
	regional_area_manager = models.CharField(max_length=100, blank=True, null=True)
	regional_director = models.CharField(max_length=100, blank=True, null=True)
	business_manager = models.CharField(max_length=100, blank=True, null=True)
	asst_manager = models.CharField(max_length=100, blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."lease_trend_summary"'


class OlympusLeaseKpisTrendMonthly(models.Model):
	"""Unmanaged mapping for the monthly KPIs table used by the dashboard.

	This mirrors the Postgres table `web_ai.olympus_lease_kpis_trend_monthly` and
	is intended for read-only access (managed = False).

	DB column renames (Python field names kept for backward-compat):
	  - property_name   → community_name (db_column='community_name')
	  - investor        → equity_partner (db_column='equity_partner')
	  - property_number → property_code  (db_column='property_code')
	  - Added: business_manager, d0_30, d30_60, d60_90,
	           income_current_month, income_last_month, income_prev_month
	"""
	property_name = models.CharField(max_length=255, blank=True, null=True, db_column='community_name')
	investor = models.CharField(max_length=255, blank=True, null=True, db_column='equity_partner')
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	regional_director = models.CharField(max_length=255, blank=True, null=True)
	senior_regional = models.CharField(max_length=255, blank=True, null=True)
	asst_manager = models.CharField(max_length=255, blank=True, null=True)
	property_number = models.IntegerField(db_column='property_code')
	enddateofmonth = models.DateField()
	kpi_month = models.CharField(max_length=20, blank=True, null=True)
	exposure = models.FloatField(blank=True, null=True)
	delinquency = models.FloatField(blank=True, null=True)
	average_turn_time = models.IntegerField(blank=True, null=True)
	service_request = models.IntegerField(blank=True, null=True)
	renewel_conversion = models.FloatField(blank=True, null=True)
	expirations = models.IntegerField(blank=True, null=True)
	renewed = models.IntegerField(blank=True, null=True)
	controllable_expense = models.BigIntegerField(blank=True, null=True)
	total_operating_expense = models.BigIntegerField(blank=True, null=True)
	# Column name contains a percent sign in the DB; map to a safer Python attribute
	rent_renewal_increase_pct = models.FloatField(db_column='rent_renewal_increase_%', blank=True, null=True)
	non_controllable_expense = models.BigIntegerField(blank=True, null=True)
	total_rental_income = models.BigIntegerField(blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)
	d0_30 = models.FloatField(blank=True, null=True)
	d30_60 = models.FloatField(blank=True, null=True)
	d60_90 = models.FloatField(blank=True, null=True)
	income_current_month = models.BigIntegerField(blank=True, null=True)
	income_last_month = models.BigIntegerField(blank=True, null=True)
	income_prev_month = models.BigIntegerField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."olympus_lease_kpis_trend_monthly"'


class FactLeaseExpirationRenewal(models.Model):
	"""Unmanaged model for web_ai.vw_fact_lease_expiration_renewal.

	Lease expiration/renewal decisions used for the renewal conversion KPI.
	Each row represents a lease with a decision (Renewed, Vacating, MTM, etc.).
	"""
	lease_exp_re_id = models.IntegerField(primary_key=True)
	site_id_property_unit_number = models.CharField(max_length=255, blank=True, null=True)
	decision = models.CharField(max_length=100, blank=True, null=True)
	lease_end_date = models.DateField(blank=True, null=True)
	import_type = models.CharField(max_length=50, blank=True, null=True)
	insert_date = models.DateTimeField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."fact_lease_expiration_renewal"'


class OlympusLeaseMoveoutReasonsTrendMonthly(models.Model):
	"""Unmanaged mapping for the move-out reasons monthly table.

	Mirror of Postgres table: web_ai.olympus_lease_moveout_reasons_trend_monthly

	DB column renames (Python field names kept for backward-compat):
	  - property_name   → community_name (db_column='community_name')
	  - investor        → equity_partner (db_column='equity_partner')
	  - property_number → property_code  (db_column='property_code')
	  - Added: business_manager
	"""
	property_name = models.CharField(max_length=255, blank=True, null=True, db_column='community_name')
	investor = models.CharField(max_length=255, blank=True, null=True, db_column='equity_partner')
	regional_area_manager = models.CharField(max_length=100, blank=True, null=True)
	regional_director = models.CharField(max_length=100, blank=True, null=True)
	senior_regional = models.CharField(max_length=100, blank=True, null=True)
	asst_manager = models.CharField(max_length=100, blank=True, null=True)
	# moveout_category is NOT NULL in the DB
	moveout_category = models.CharField(max_length=50)
	enddateofmonth = models.DateField()
	property_number = models.IntegerField(db_column='property_code')
	# large/kpi-style text field; DB max length observed as 4000
	kpi_month = models.CharField(max_length=4000, blank=True, null=True)
	move_out_count = models.IntegerField(blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."olympus_lease_moveout_reasons_trend_monthly"'


class CardDrillthrough(models.Model):
	"""Unmanaged model for web_ai.card_drillthrough materialized view.

	This view contains financial income/budget drill-through data with
	category hierarchies and property-level metrics. Used for detailed
	financial reporting and analysis.

	Total rows: ~7.8M records

	Note: This is a materialized view without a primary key.
	Use .values() or .values_list() queries for best results.
	Direct model instance access may have limitations.

	Updated 2026-03-24: View restructured.
	- property_name/community → community_name
	- investor → equity_partner
	- Added: property_code, business_manager, property_code_with_community_name
	- Removed: property_id, ctid
	"""
	# Use category_id as pseudo-primary key for Django ORM compatibility
	# (materialized views don't have true primary keys)
	category_id = models.IntegerField(primary_key=True)
	entity_id = models.IntegerField(blank=True, null=True)
	community_name = models.TextField(blank=True, null=True)
	property_code = models.IntegerField(blank=True, null=True)
	property_code_with_community_name = models.TextField(blank=True, null=True)
	category_name = models.CharField(max_length=255, blank=True, null=True)
	equity_partner = models.CharField(max_length=100, blank=True, null=True)
	regional_area_manager = models.CharField(max_length=100, blank=True, null=True)
	business_manager = models.CharField(max_length=100, blank=True, null=True)
	# Column name contains special characters; use db_column to map it
	regional_vp_sr_vp = models.CharField(max_length=100, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	parent_category_name = models.TextField(blank=True, null=True)
	sub_category_name = models.CharField(max_length=255, blank=True, null=True)
	sub_sub_category_name = models.CharField(max_length=255, blank=True, null=True)
	month_end_date = models.DateTimeField(blank=True, null=True)
	# Income values are PostgreSQL 'money' type - Django will handle as decimal/string
	income_values = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	total_units = models.IntegerField(blank=True, null=True)
	income_values_all = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	income_values_per_unit_all = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	solddate_modified = models.DateTimeField(blank=True, null=True)
	acquisition_date = models.DateField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."card_drillthrough"'


class UserRoles(models.Model):
	"""Unmanaged view mapping for web_ai.user_roles.

	Columns discovered via database inspection (2026-02-05):
	- entity_id (integer)
	- email (text)

	This model is read-only (managed=False) and maps to the `web_ai.user_roles` view.
	"""
	entity_id = models.IntegerField(blank=True, null=True)
	email = models.CharField(max_length=255, blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."user_roles"'


class CardTransactions(models.Model):
	"""Unmanaged model for web_ai.card_transactions materialized view."""
	cardholder = models.TextField(blank=True, null=True)
	merchant = models.TextField(blank=True, null=True)
	transaction_date_clean = models.DateField(blank=True, null=True)
	transaction_id = models.CharField(max_length=50, blank=True, null=True)
	transaction_date = models.DateField(blank=True, null=True)
	post_date = models.DateField(blank=True, null=True)
	transaction_amount = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	merchant_surcharge = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	account_number = models.CharField(max_length=50, blank=True, null=True)
	cardholder_last_name = models.CharField(max_length=100, blank=True, null=True)
	cardholder_first_name = models.CharField(max_length=100, blank=True, null=True)
	cardholder_middle_initial = models.CharField(max_length=10, blank=True, null=True)
	central_bill_account = models.CharField(max_length=50, blank=True, null=True)
	billed_to_account = models.CharField(max_length=50, blank=True, null=True)
	diversion_account = models.CharField(max_length=50, blank=True, null=True)
	parent_merchant_name = models.CharField(max_length=255, blank=True, null=True)
	merchant_name = models.CharField(max_length=255, blank=True, null=True)
	original_merchant_name = models.CharField(max_length=255, blank=True, null=True)
	mcc = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	mcc_description = models.CharField(max_length=255, blank=True, null=True)
	merchant_type = models.CharField(max_length=50, blank=True, null=True)
	merchant_address_1 = models.CharField(max_length=255, blank=True, null=True)
	merchant_address_2 = models.CharField(max_length=255, blank=True, null=True)
	merchant_city = models.CharField(max_length=100, blank=True, null=True)
	merchant_state_province = models.CharField(max_length=100, blank=True, null=True)
	merchant_country = models.CharField(max_length=100, blank=True, null=True)
	merchant_postal_code = models.CharField(max_length=20, blank=True, null=True)
	transaction_code = models.CharField(max_length=50, blank=True, null=True)
	transaction_code_reason_code = models.CharField(max_length=50, blank=True, null=True)
	sales_tax = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	settled_currency = models.CharField(max_length=10, blank=True, null=True)
	original_currency = models.CharField(max_length=10, blank=True, null=True)
	original_amount = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	exchange_rate = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	item_description = models.CharField(max_length=255, blank=True, null=True)
	item_unit_price_amount = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	item_quantity = models.IntegerField(blank=True, null=True)
	item_detail_tax_amount = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	line_item_total = models.DecimalField(max_digits=10, decimal_places=4, blank=True, null=True)
	chart_of_accounts = models.CharField(max_length=100, blank=True, null=True)
	indicator_1099 = models.CharField(max_length=10, blank=True, null=True)
	socio_economic_indicator_1 = models.CharField(max_length=50, blank=True, null=True)
	socio_economic_indicator_2 = models.CharField(max_length=50, blank=True, null=True)
	coa_segment_value_1 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_2 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_3 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_4 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_5 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_6 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_7 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_8 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_9 = models.CharField(max_length=100, blank=True, null=True)
	coa_segment_value_10 = models.CharField(max_length=100, blank=True, null=True)
	hierarchy_id = models.CharField(max_length=50, blank=True, null=True)
	hierarchy_description = models.CharField(max_length=255, blank=True, null=True)
	reference_number = models.CharField(max_length=100, blank=True, null=True)
	transaction_convenience_check_number = models.CharField(max_length=50, blank=True, null=True)
	transaction_authorization_number = models.CharField(max_length=50, blank=True, null=True)
	customer_code = models.CharField(max_length=50, blank=True, null=True)
	transaction_type = models.CharField(max_length=50, blank=True, null=True)
	dispute_indicator = models.CharField(max_length=10, blank=True, null=True)
	dispute_status = models.CharField(max_length=50, blank=True, null=True)
	transaction_export_status_code = models.CharField(max_length=50, blank=True, null=True)
	transaction_approval_status = models.CharField(max_length=50, blank=True, null=True)
	approval_indicator_1 = models.CharField(max_length=10, blank=True, null=True)
	transaction_approver_name_1 = models.CharField(max_length=100, blank=True, null=True)
	approval_indicator_2 = models.CharField(max_length=10, blank=True, null=True)
	transaction_approver_name_2 = models.CharField(max_length=100, blank=True, null=True)
	approval_indicator_3 = models.CharField(max_length=10, blank=True, null=True)
	transaction_approver_name_3 = models.CharField(max_length=100, blank=True, null=True)
	approval_indicator_4 = models.CharField(max_length=10, blank=True, null=True)
	transaction_approver_name_4 = models.CharField(max_length=100, blank=True, null=True)
	approval_indicator_5 = models.CharField(max_length=10, blank=True, null=True)
	transaction_approver_name_5 = models.CharField(max_length=100, blank=True, null=True)
	custom_field_value_1 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_2 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_3 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_4 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_5 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_6 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_7 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_8 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_9 = models.CharField(max_length=255, blank=True, null=True)
	custom_field_value_10 = models.CharField(max_length=255, blank=True, null=True)
	transaction_notes = models.CharField(max_length=1000, blank=True, null=True)
	order_id = models.CharField(max_length=50, blank=True, null=True)
	order_status = models.CharField(max_length=50, blank=True, null=True)
	requestor = models.CharField(max_length=100, blank=True, null=True)
	row_hash_key = models.CharField(max_length=1000, primary_key=True)
	insert_timestamp = models.DateTimeField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."card_transactions"'


class FinanceKpiScorecard(models.Model):
	"""Unmanaged materialized view for finance KPI scorecard metrics.

	Updated 2026-03-24: View restructured.
	- community → community_name
	- investor → equity_partner
	- Added: property_code, business_manager
	- Removed: property_id
	"""
	# Use property_code as pseudo-primary key for Django ORM compatibility
	community_name = models.TextField(blank=True, null=True)
	property_code = models.IntegerField(primary_key=True)
	regional_vp_sr_vp = models.CharField(max_length=255, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	equity_partner = models.CharField(max_length=255, blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)
	month_end_date = models.DateField(blank=True, null=True)
	current_month = models.CharField(max_length=32, blank=True, null=True)
	actual = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	period_pct_month = models.FloatField(blank=True, null=True)
	period_pct_quarter = models.FloatField(blank=True, null=True)
	period_pct_year = models.FloatField(blank=True, null=True)
	sum_income_value_per_unit = models.FloatField(blank=True, null=True)
	yoy_operating_revenue = models.FloatField(blank=True, null=True)
	yoy_operating_expense = models.FloatField(blank=True, null=True)
	noi_percent_revenue = models.FloatField(blank=True, null=True, db_column='noi_as_%_of_revenue')
	executed_rent_yoy = models.FloatField(blank=True, null=True, db_column='executed_rent_yoy_percent')
	in_place_rent_per_sqft = models.FloatField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."finance_kpi_scorecard"'


class FinanceDrillThrough(models.Model):
	"""Finance drill-through view providing income/expense hierarchy details.

	Updated 2026-03-24: View restructured.
	- community → community_name
	- investor → equity_partner
	- Added: quarter_start
	- Removed: id, parent_prev_qtr_month_total, sub_category_prev_qtr_month_total
	"""

	# Use community_name as pseudo-primary key for Django ORM compatibility
	# (materialized views don't have true primary keys)
	community_name = models.TextField(primary_key=True)
	equity_partner = models.CharField(max_length=255, blank=True, null=True)
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	regional_vp_sr_vp = models.CharField(
		max_length=255,
		blank=True,
		null=True,
		db_column='Regional VP  | Sr. VP',
	)
	business_manager = models.CharField(max_length=255, blank=True, null=True)
	month_end_date = models.DateField(blank=True, null=True)
	year = models.IntegerField(blank=True, null=True)
	quarter = models.IntegerField(blank=True, null=True)
	quarter_start = models.DateField(blank=True, null=True)
	month_name = models.CharField(max_length=32, blank=True, null=True)
	parent_category_name = models.CharField(max_length=255, blank=True, null=True)
	sub_category_name = models.CharField(max_length=255, blank=True, null=True)
	sub_sub_category_name = models.CharField(max_length=255, blank=True, null=True)
	actual = models.CharField(max_length=50, blank=True, null=True)
	per_unit = models.DecimalField(max_digits=14, decimal_places=2, blank=True, null=True)
	sub_sub_category_period_pct = models.DecimalField(
		max_digits=8,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_sub_category_month_period_pct',
	)
	sub_sub_category_quarter_actual_total = models.DecimalField(
		max_digits=18,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_sub_category_quarter_actual_total',
	)
	sub_sub_category_quarter_total_per_unit = models.DecimalField(
		max_digits=14,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_sub_category_quarter_total_per_unit',
	)
	sub_sub_category_quarter_period_pct = models.DecimalField(
		max_digits=8,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_sub_category_quarter_period_pct',
	)
	parent_category_total = models.DecimalField(
		max_digits=18,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='parent_month_total',
	)
	parent_total_per_unit = models.DecimalField(
		max_digits=14,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='parent_month_total_per_unit',
	)
	parent_quarter_actual_total = models.DecimalField(
		max_digits=18,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='parent_quarter_actual_total',
	)
	parent_quarter_period_pct = models.DecimalField(
		max_digits=8,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='parent_quarter_period_pct',
	)
	parent_quarter_total_per_unit = models.DecimalField(
		max_digits=14,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='parent_quarter_total_per_unit',
	)
	parent_period_pct = models.DecimalField(
		max_digits=8,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='parent_monthly_period_pct',
	)
	sub_category_total = models.DecimalField(
		max_digits=18,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_category_monthly_total',
	)
	sub_category_total_per_unit = models.DecimalField(
		max_digits=14,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_category_month_total_per_unit',
	)
	sub_category_quarter_actual_total = models.DecimalField(
		max_digits=18,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_category_quarter_actual_total',
	)
	sub_category_quarter_total_per_unit = models.DecimalField(
		max_digits=14,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_category_quarter_total_per_unit',
	)
	sub_category_quarter_period_pct = models.DecimalField(
		max_digits=8,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_category_quarter_period_pct',
	)
	sub_category_period_pct = models.DecimalField(
		max_digits=8,
		decimal_places=2,
		blank=True,
		null=True,
		db_column='sub_category_monthly_period_pct',
	)

	class Meta:
		managed = False
		db_table = '"web_ai"."finance_drill_through"'


class TotalUnitOccupancyDrillThrough(models.Model):
	"""Unmanaged materialized view for unit occupancy drill-through data.

	Updated 2026-03-24: View was heavily restructured.
	- property_name/community → community_name
	- investor → equity_partner
	- regional_vp/regional_director → 'Regional VP  | Sr. VP'
	- regional_manager → regional_area_manager (unchanged)
	- floor_plan → 'Floor Plan', beds_baths → 'Beds/Baths', etc.
	- Added: business_manager, property_code, best_price_monthly_effective_rent,
	  make_ready_date, insert_date, last_effrent, monthly_effective_rent,
	  available_as_of_update, type_not_ready_past_dates
	- Removed: id, property_name, community, investor, regional_vp, regional_director,
	  regional_manager, unit_identifier, onesite_id, site_unit_id, floor_plan (old),
	  beds_baths (old), amenity_value (old), resident_name (old), effective_rent (old),
	  move_in_date (old), lease_start (old), lease_end (old), lease_term (old),
	  best_price, best_term, 12_month_price, date_unit_available, exposure_8_weeks,
	  ntv_flag, unit_type, status, move_out (old)
	"""
	# Identity
	site_id_property_unit_number = models.CharField(max_length=60, primary_key=True)
	community_name = models.TextField(blank=True, null=True)
	property_code = models.IntegerField(blank=True, null=True)
	property_code_with_community_name = models.TextField(blank=True, null=True)
	unit = models.TextField(blank=True, null=True)

	# Unit details
	floor_plan = models.TextField(blank=True, null=True, db_column='Floor Plan')
	beds_baths = models.TextField(blank=True, null=True, db_column='Beds/Baths')
	amenity_value = models.TextField(blank=True, null=True, db_column='Amenity Value')
	floor_level = models.FloatField(blank=True, null=True)
	unit_condition = models.TextField(blank=True, null=True)

	# Dates
	move_in = models.DateField(blank=True, null=True, db_column='Move In')
	lease_start = models.DateField(blank=True, null=True, db_column='Lease Start')
	lease_end = models.DateField(blank=True, null=True, db_column='Lease End')
	move_out_date = models.DateField(blank=True, null=True)
	scheduled_move_in = models.DateField(blank=True, null=True)
	make_ready_date = models.DateField(blank=True, null=True)
	insert_date = models.DateTimeField(blank=True, null=True)
	available_as_of_update = models.DateTimeField(blank=True, null=True)

	# Resident
	resident_name = models.TextField(blank=True, null=True, db_column='Resident Name')
	lease_term = models.IntegerField(blank=True, null=True, db_column='Lease Term')

	# Financial
	effective_rent = models.TextField(blank=True, null=True, db_column='Effective Rent')
	market_rent = models.TextField(blank=True, null=True, db_column='Market Rent')
	lease_rent = models.TextField(blank=True, null=True)
	last_effrent = models.TextField(blank=True, null=True)
	best_price_monthly_effective_rent = models.TextField(blank=True, null=True)
	best_price_term = models.IntegerField(blank=True, null=True)
	monthly_effective_rent = models.TextField(blank=True, null=True)
	forecasted_trade_out = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)

	# Status
	type = models.TextField(blank=True, null=True)
	leased_not_leased = models.TextField(blank=True, null=True, db_column='Leased/Not Leased')
	vacant_status = models.TextField(blank=True, null=True, db_column='Vacant Status')
	unit_available_flag = models.IntegerField(blank=True, null=True)
	turn_time = models.IntegerField(blank=True, null=True)
	not_ready_past_dates = models.IntegerField(blank=True, null=True)
	days_on_market = models.IntegerField(blank=True, null=True)
	days_until_vacant = models.IntegerField(blank=True, null=True)
	days_vacant = models.IntegerField(blank=True, null=True)
	mr_day_variance = models.IntegerField(blank=True, null=True)
	type_not_ready_past_dates = models.TextField(blank=True, null=True)
	unit_vacant_over_30 = models.IntegerField(blank=True, null=True)

	# Move-out
	move_out_reason = models.TextField(blank=True, null=True)

	# Organizational
	regional_vp = models.TextField(blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.TextField(blank=True, null=True)
	business_manager = models.TextField(blank=True, null=True)
	equity_partner = models.TextField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."total_unit_occupancy_drill_through"'


class DelinquencyDrillThrough(models.Model):
	"""Unmanaged materialized view for delinquency drill-through data.

	Maps to web_ai.delinquency_drill_through materialized view (30 columns).
	Data source: Contains detailed delinquency records with financial breakdowns.

	MV column changes (March 2026):
	  - community       → community_name
	  - investor        → equity_partner
	  - Added: property_code_with_community_name, business_manager
	  - property_name still exists (kept alongside new columns)
	"""
	# Identification columns
	property_name = models.TextField(blank=True, null=True)
	community_name = models.TextField(blank=True, null=True)
	unit_number_name = models.TextField(blank=True, null=True, db_column='Unit_Number/Name')
	unit_number = models.CharField(max_length=20, blank=True, null=True)
	property_code_with_community_name = models.CharField(max_length=255, blank=True, null=True)

	# Categorization columns
	code_description = models.CharField(max_length=60, blank=True, null=True)
	delinquency_status = models.TextField(blank=True, null=True)
	is_employee_lease_status = models.TextField(blank=True, null=True)
	late_nsf_value = models.TextField(blank=True, null=True)
	is_under_eviction = models.TextField(blank=True, null=True)

	# Financial columns - primary delinquency amounts
	total_delinquent = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	total_prepaid = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)

	# Age bucket columns
	days_0_30 = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True, db_column='0-30 Days')
	days_30_60 = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True, db_column='30-60 Days')
	days_60_90 = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True, db_column='60-90 Days')
	days_90_plus = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True, db_column='90 plus days')

	# Additional financial details
	prorate_credits = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	deposits_held = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	outstanding_deposit = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)

	# Date columns
	notice_date = models.DateField(blank=True, null=True)
	fiscal_as_of_month_year = models.TextField(blank=True, null=True, db_column='Fiscal As Of month Year')
	fiscal_as_of = models.DateTimeField(blank=True, null=True)
	delinquent_as_of_date = models.DateTimeField(blank=True, null=True)

	# Organizational hierarchy
	regional_vp = models.CharField(max_length=100, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=100, blank=True, null=True)
	equity_partner = models.CharField(max_length=255, blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)

	# Metadata columns
	row_num = models.BigIntegerField(primary_key=True, db_column='RowNum')
	total_delinquent_as_of_date = models.TextField(blank=True, null=True)
	total_prepaid_as_of_date = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."delinquency_drill_through"'


class ServiceRequestDrillThrough(models.Model):
	"""Unmanaged model for service_request_drill_through materialized view.

	Represents service request data including work orders, maintenance requests,
	and their completion status across properties.

	Note: unique_key is constructed as: site_id_property_unit_number + "-" + request_number
	Chart logic filters for records where move_in_date is not blank and calculates
	requests created within 5 days of move-in date.

	Updated 2026-03-24: View restructured.
	- property_name/community → community_name
	- investor → equity_partner
	- Added: property_code, business_manager, property_code_with_community_name
	"""
	community_name = models.TextField(blank=True, null=True)
	property_code = models.IntegerField(blank=True, null=True)
	property_code_with_community_name = models.TextField(blank=True, null=True)
	request_number = models.CharField(max_length=20, primary_key=True)
	unit_number = models.CharField(max_length=60, blank=True, null=True)
	created_date = models.DateField(blank=True, null=True)
	completed_date_time = models.DateTimeField(blank=True, null=True)
	days_open = models.IntegerField(blank=True, null=True)
	requestor = models.CharField(max_length=60, blank=True, null=True)
	category = models.CharField(max_length=100, blank=True, null=True)
	item = models.CharField(max_length=256, blank=True, null=True)
	issue = models.CharField(max_length=256, blank=True, null=True)
	assigned_to = models.CharField(max_length=80, blank=True, null=True)
	status = models.CharField(max_length=20, blank=True, null=True)
	work_notes = models.CharField(max_length=1024, blank=True, null=True)
	site_id_property_unit_number = models.CharField(max_length=80, blank=True, null=True)
	unique_key = models.TextField(blank=True, null=True)
	avg_time_spent = models.IntegerField(blank=True, null=True)
	completing_system = models.CharField(max_length=100, blank=True, null=True)
	floor_plan = models.CharField(max_length=30, blank=True, null=True)
	move_in_date = models.DateField(blank=True, null=True)
	regional_vp = models.CharField(max_length=100, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=100, blank=True, null=True)
	equity_partner = models.CharField(max_length=255, blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."service_request_drill_through"'


class AvgTurnTimeDrillThrough(models.Model):
	"""Unmanaged model for avg_turn_time_drill_through materialized view.

	Represents unit turn time data including move-out dates, make-ready dates,
	vacant days, and associated expenses across properties.

	MV column changes (March 2026):
	  - property_name   → property_code_with_community_name
	  - community       → community_name
	  - investor        → equity_partner
	  - Added: property_code, business_manager, number_of_make_ready_days
	"""
	property_code = models.CharField(max_length=50, blank=True, null=True)
	community_name = models.CharField(max_length=255, blank=True, null=True)
	property_code_with_community_name = models.CharField(max_length=255, blank=True, null=True)
	regional_vp = models.CharField(max_length=255, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	equity_partner = models.CharField(max_length=255, blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)
	unit = models.CharField(max_length=100, blank=True, null=True)
	floor_plan = models.CharField(max_length=100, blank=True, null=True, db_column='Floor Plan')
	previous_lease_move_out = models.DateField(blank=True, null=True, db_column='Previous Lease Move Out')
	make_ready_date = models.DateField(blank=True, null=True, db_column='Make Ready Date')
	make_ready_date_errored = models.IntegerField(blank=True, null=True, db_column='Make Ready Date Errored')
	turn_time_measure_second = models.IntegerField(blank=True, null=True)
	move_in_date = models.DateField(blank=True, null=True)
	vacant_days = models.IntegerField(blank=True, null=True)
	previously_occupied_time = models.CharField(max_length=50, blank=True, null=True)
	onesite_id_property_unit = models.CharField(max_length=255, primary_key=True, db_column='OneSiteID-Property-Unit')
	capx_expense = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	rehab_expense = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	standard_expense = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	category_name = models.CharField(max_length=255, blank=True, null=True)
	cost_type = models.CharField(max_length=100, blank=True, null=True)
	gl_code = models.CharField(max_length=50, blank=True, null=True)
	gl_description = models.CharField(max_length=255, blank=True, null=True)
	gl_type_invoice = models.CharField(max_length=100, blank=True, null=True)
	invoice_date = models.DateField(blank=True, null=True)
	invoice_status = models.CharField(max_length=100, blank=True, null=True)
	irn = models.CharField(max_length=100, blank=True, null=True, db_column='IRN')
	posting_date = models.DateField(blank=True, null=True)
	process_status = models.CharField(max_length=100, blank=True, null=True)
	sum_of_line_item_total = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	turn_cost_by_unit = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	number_of_make_ready_days = models.IntegerField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."avg_turn_time_drill_through"'


class TradeOutDrillThrough(models.Model):
	"""Unmanaged model for trade_out_drill_through materialized view.

	Represents lease trade-out analysis comparing current and previous leases,
	including rent changes, concessions, and lease terms across properties.

	Trade Out metrics show the difference between previous and current lease
	effective rents, helping identify renewal pricing strategies and revenue trends.

	Total rows: ~111K records

	Updated 2026-03-24: View restructured.
	- property_name/community → community_name
	- investor → equity_partner
	- Added: property_code, business_manager, property_code_with_community_name
	"""
	community_name = models.TextField(blank=True, null=True)
	property_code = models.IntegerField(blank=True, null=True)
	property_code_with_community_name = models.TextField(blank=True, null=True)
	unit = models.CharField(max_length=100, blank=True, null=True)
	floor_plan = models.CharField(max_length=100, blank=True, null=True, db_column='Floor Plan')
	renewal_new_lease = models.CharField(max_length=50, blank=True, null=True, db_column='Renewal/New Lease')
	current_lease_start_date = models.DateField(blank=True, null=True, db_column='Current Lease Start Date')
	trade_out_dollar = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True, db_column='Trade Out $')
	trade_out_percent = models.DecimalField(max_digits=20, decimal_places=18, blank=True, null=True, db_column='Trade Out %')
	# PostgreSQL money type - store as string to match DB behavior
	current_lease_concession = models.CharField(max_length=50, blank=True, null=True, db_column='Current lease Concession')
	current_lease_term = models.IntegerField(blank=True, null=True, db_column='Current Lease Term')
	# PostgreSQL money type - store as string to match DB behavior
	current_lease_effective_rent = models.CharField(max_length=50, blank=True, null=True, db_column='Current Lease Effective Rent')
	previous_lease_term = models.IntegerField(blank=True, null=True, db_column='Previous Lease Term')
	# PostgreSQL money type - store as string to match DB behavior
	previous_lease_effective_rent = models.CharField(max_length=50, blank=True, null=True, db_column='Previous Lease Effective Rent')
	current_lease_type = models.CharField(max_length=50, blank=True, null=True, db_column='Current Lease Type')
	current_lease_end_date = models.DateField(blank=True, null=True, db_column='Current Lease End Date')
	previous_lease_start_date = models.DateField(blank=True, null=True, db_column='Previous Lease Start Date')
	previous_lease_end_date = models.DateField(blank=True, null=True, db_column='Previous Lease End Date')
	onesite_id_property_unit = models.CharField(max_length=255, primary_key=True, db_column='OneSiteID | Property # | Unit #')
	regional_vp = models.CharField(max_length=255, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	equity_partner = models.CharField(max_length=255, blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)
	current_lease_app_signed_date = models.DateField(blank=True, null=True, db_column='Current_lease_App_Signed Date')
	lease_start_date_month_year = models.TextField(blank=True, null=True)
	property_unit_number = models.TextField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."trade_out_drill_through"'


class UnitLevelDrillThrough(models.Model):
	"""Unmanaged model for the unit_level_drill_through materialized view."""
	site_id_property_unit_number = models.CharField(max_length=50, primary_key=True)
	lease_id = models.CharField(max_length=20, blank=True, null=True, db_column='Lease ID')
	move_in_date = models.DateField(blank=True, null=True, db_column='Move_In_Date')
	lease_start_date = models.DateField(blank=True, null=True, db_column='LeaseStartDate')
	actual_lease_end = models.DateField(blank=True, null=True, db_column='ActualLeaseEnd')
	lease_term = models.IntegerField(blank=True, null=True, db_column='Lease Term')
	previous_term = models.IntegerField(blank=True, null=True)
	effective_rent = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True, db_column='EffRent')
	previous_lease_effective_rent = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True, db_column='Previous Lease Effetive Rent')
	trade_out_dollars = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	trade_out_pct = models.DecimalField(max_digits=20, decimal_places=18, blank=True, null=True)
	move_out_notice_date = models.DateField(blank=True, null=True, db_column='MoveOutNoticeDate')
	actual_move_out_date = models.DateField(blank=True, null=True, db_column='ActualMoveOutDate')
	rate_type = models.CharField(max_length=20, blank=True, null=True, db_column='RateType')
	move_out_reason = models.CharField(max_length=120, blank=True, null=True, db_column='move_out_reason')
	days_occupied = models.IntegerField(blank=True, null=True, db_column='days_occupied')
	is_employee_lease = models.BooleanField(blank=True, null=True, db_column='is_employee_lease')
	bedrooms_bathrooms = models.TextField(blank=True, null=True, db_column='bedrooms_bathrooms')
	unit_number = models.CharField(max_length=30, blank=True, null=True, db_column='unit_number')
	request_number = models.CharField(max_length=20, blank=True, null=True, db_column='request_number')
	item = models.CharField(max_length=256, blank=True, null=True, db_column='item')
	created_date_time = models.DateTimeField(blank=True, null=True, db_column='created_date_time')
	completed_date_time = models.DateTimeField(blank=True, null=True, db_column='completed_date_time')
	status = models.CharField(max_length=20, blank=True, null=True, db_column='status')
	amenity = models.CharField(max_length=100, blank=True, null=True, db_column='Amenity')
	amenity_level = models.CharField(max_length=30, blank=True, null=True, db_column='amenity_level')
	amenity_type = models.CharField(max_length=20, blank=True, null=True, db_column='amenity_type')
	amenity_cost = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True, db_column='amenity_cost')
	scheduled_lease_end = models.DateField(blank=True, null=True, db_column='ScheduledLeaseEnd')
	effective_lease_start_date = models.DateField(blank=True, null=True, db_column='effective_lease_start_date')
	total_days_since_unit_acquired = models.IntegerField(blank=True, null=True, db_column='total_days_since_unit_acquired')
	effective_days_occupied = models.IntegerField(blank=True, null=True, db_column='effective_days_occupied')
	business_manager = models.CharField(max_length=255, blank=True, null=True, db_column='business_manager')

	class Meta:
		managed = False
		db_table = '"web_ai"."unit_level_drill_through"'


class UnitLeaseDetail(models.Model):
	"""Unmanaged model for the `web_ai.unit_lease_detail` materialized view.

	Split-out from unit_level_drill_through (2026-04-20) — one row per lease.
	"""
	site_id_property_unit_number = models.CharField(max_length=50, primary_key=True)
	unit_number = models.CharField(max_length=30, blank=True, null=True)
	bedrooms_bathrooms = models.TextField(blank=True, null=True)
	resident_name = models.CharField(max_length=200, blank=True, null=True)
	lease_id = models.CharField(max_length=20, blank=True, null=True)
	rate_type = models.CharField(max_length=20, blank=True, null=True)
	is_employee_lease = models.BooleanField(blank=True, null=True)
	move_in_date = models.DateField(blank=True, null=True)
	lease_start_date = models.DateField(blank=True, null=True)
	scheduled_lease_end = models.DateField(blank=True, null=True)
	actual_lease_end = models.DateField(blank=True, null=True)
	move_out_notice_date = models.DateField(blank=True, null=True)
	actual_move_out_date = models.DateField(blank=True, null=True)
	move_out_reason = models.CharField(max_length=120, blank=True, null=True)
	lease_term = models.IntegerField(blank=True, null=True)
	previous_term = models.IntegerField(blank=True, null=True)
	effective_rent = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	previous_lease_effective_rent = models.DecimalField(max_digits=19, decimal_places=2, blank=True, null=True)
	trade_out_dollars = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True)
	trade_out_pct = models.DecimalField(max_digits=20, decimal_places=18, blank=True, null=True)
	days_occupied = models.IntegerField(blank=True, null=True)
	effective_lease_start_date = models.DateField(blank=True, null=True)
	effective_days_occupied = models.IntegerField(blank=True, null=True)
	total_days_since_unit_acquired = models.IntegerField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."unit_lease_detail"'


class UnitServiceRequestHistory(models.Model):
	"""Unmanaged model for the `web_ai.unit_service_request_history` materialized view.

	Split-out from unit_level_drill_through (2026-04-20) — one row per service request.
	"""
	site_id_property_unit_number = models.CharField(max_length=80, primary_key=True)
	request_number = models.CharField(max_length=20, blank=True, null=True)
	item = models.CharField(max_length=256, blank=True, null=True)
	status = models.CharField(max_length=20, blank=True, null=True)
	created_date_time = models.DateTimeField(blank=True, null=True)
	completed_date_time = models.DateTimeField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."unit_service_request_history"'


class UnitAmenityDetails(models.Model):
	"""Unmanaged model for the `web_ai.unit_amenity_details` materialized view.

	Split-out from unit_level_drill_through (2026-04-20) — one row per amenity.
	"""
	site_id_property_unit_number = models.CharField(max_length=50, primary_key=True)
	amenity = models.CharField(max_length=100, blank=True, null=True)
	amenity_level = models.CharField(max_length=30, blank=True, null=True)
	amenity_type = models.CharField(max_length=20, blank=True, null=True)
	amenity_cost = models.FloatField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."unit_amenity_details"'


class MoveOutReasonsDrillThrough(models.Model):
	"""Unmanaged model for the `web_ai.move_out_reasons_drill_through` materialized view.

	Columns (updated 2026-03-24):
	- community_name  (was: property_name / community)
	- "Regional VP  | Sr. VP"
	- regional_area_manager
	- business_manager  (NEW)
	- "Lease ID"
	- unit
	- "Beds/Baths"
	- "Lease Rent"
	- "Lease Term"
	- "Move-In Date"
	- "Move-Out Date"
	- "Move-Out Category"
	- "Move-Out Reason"
	- "OneSiteID-Property-Unit"
	"""
	community_name = models.TextField(blank=True, null=True)
	onesite_id_property_unit = models.CharField(max_length=255, primary_key=True, db_column='OneSiteID-Property-Unit')
	regional_vp = models.CharField(max_length=255, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	business_manager = models.CharField(max_length=255, blank=True, null=True)
	lease_id = models.CharField(max_length=128, blank=True, null=True, db_column='Lease ID')
	unit = models.TextField(blank=True, null=True)
	beds_baths = models.CharField(max_length=64, blank=True, null=True, db_column='Beds/Baths')
	lease_rent = models.DecimalField(max_digits=15, decimal_places=2, blank=True, null=True, db_column='Lease Rent')
	lease_term = models.IntegerField(blank=True, null=True, db_column='Lease Term')
	move_in_date = models.DateField(blank=True, null=True, db_column='Move-In Date')
	move_out_date = models.DateField(blank=True, null=True, db_column='Move-Out Date')
	move_out_category = models.CharField(max_length=255, blank=True, null=True, db_column='Move-Out Category')
	move_out_reason = models.TextField(blank=True, null=True, db_column='Move-Out Reason')

	class Meta:
		managed = False
		db_table = '"web_ai"."move_out_reasons_drill_through"'


class Demographics(models.Model):
	"""Unmanaged model for web_ai.demographics materialized view.

	Contains resident demographic and employment data across properties.

	Updated 2026-03-24:
	- property_name → community_name
	- Added: property_code, property_code_with_community_name, Regional VP | Sr. VP,
	  regional_area_manager, equity_partner
	- Removed: insert_date, update_date
	"""
	community_name = models.CharField(max_length=100, blank=True, null=True)
	property_code = models.IntegerField(blank=True, null=True)
	property_code_with_community_name = models.TextField(blank=True, null=True)
	site_id_property_unit_number = models.CharField(max_length=100, primary_key=True)
	regional_vp = models.CharField(max_length=255, blank=True, null=True, db_column='Regional VP  | Sr. VP')
	regional_area_manager = models.CharField(max_length=255, blank=True, null=True)
	equity_partner = models.CharField(max_length=100, blank=True, null=True)
	resident_member_id = models.IntegerField(blank=True, null=True)
	unit_number = models.CharField(max_length=1000, blank=True, null=True)
	
	# Employment information - numeric fields are numeric(30,4) in DB
	current_employment_additional_annual_income = models.CharField(max_length=100, blank=True, null=True)
	current_employment_address = models.CharField(max_length=1000, blank=True, null=True)
	current_employment_estimated_annual_income = models.DecimalField(max_digits=30, decimal_places=4, blank=True, null=True)
	current_employment_job_title = models.CharField(max_length=100, blank=True, null=True)
	current_employment_job_type = models.CharField(max_length=100, blank=True, null=True)
	current_employment_length_of_employment = models.CharField(max_length=100, blank=True, null=True)
	current_employment_miles_to_work = models.DecimalField(max_digits=30, decimal_places=4, blank=True, null=True)
	current_employment_name = models.CharField(max_length=100, blank=True, null=True)
	current_employment_start_date = models.DateField(blank=True, null=True)
	
	# Demographics - age is integer in DB
	age = models.IntegerField(blank=True, null=True)
	citizenship = models.CharField(max_length=100, blank=True, null=True)
	contact_primary_language = models.CharField(max_length=100, blank=True, null=True)
	ethnicity = models.CharField(max_length=100, blank=True, null=True)
	gender = models.CharField(max_length=1000, blank=True, null=True)
	marital_status = models.CharField(max_length=1000, blank=True, null=True)
	
	# Resident flags
	co_signer = models.CharField(max_length=100, blank=True, null=True)
	criminal_history = models.CharField(max_length=100, blank=True, null=True)
	email = models.CharField(max_length=100, blank=True, null=True)
	employee = models.CharField(max_length=100, blank=True, null=True)
	
	# Personal info
	first_name = models.CharField(max_length=100, blank=True, null=True)
	middle_name = models.CharField(max_length=100, blank=True, null=True)
	last_name = models.CharField(max_length=100, blank=True, null=True)
	forwarding_address = models.CharField(max_length=1000, blank=True, null=True)
	guarantor = models.CharField(max_length=1000, blank=True, null=True)
	home_phone = models.CharField(max_length=1000, blank=True, null=True)
	
	# Lease info
	lease_signer = models.CharField(max_length=1000, blank=True, null=True)
	length_of_stay = models.CharField(max_length=1000, blank=True, null=True)
	occupant = models.CharField(max_length=1000, blank=True, null=True)
	opt_in_for_email_notifications = models.CharField(max_length=1000, blank=True, null=True)
	relationship_household_status = models.CharField(max_length=1000, blank=True, null=True)
	resident_since = models.DateField(blank=True, null=True)
	applied_date = models.DateField(blank=True, null=True)
	contact_level_status = models.CharField(max_length=1000, blank=True, null=True)
	
	# Payment info
	custom_payment_plan_name = models.CharField(max_length=1000, blank=True, null=True)
	household_language = models.CharField(max_length=1000, blank=True, null=True)
	household_name = models.CharField(max_length=1000, blank=True, null=True)
	lease_start_date = models.DateField(blank=True, null=True)
	lease_end_date = models.DateField(blank=True, null=True)
	lease_level_occupancy_status = models.CharField(max_length=1000, blank=True, null=True)
	ledger_balance = models.DecimalField(max_digits=30, decimal_places=4, blank=True, null=True)
	payment_plan_name = models.CharField(max_length=1000, blank=True, null=True)
	
	# Screening
	screening_current_historical = models.CharField(max_length=1000, blank=True, null=True)
	screening_decision = models.CharField(max_length=1000, blank=True, null=True)
	screening_submission_date = models.DateField(blank=True, null=True)
	screening_decision_by = models.CharField(max_length=1000, blank=True, null=True)
	screening_decision_date = models.DateField(blank=True, null=True)
	screening_override_decision = models.CharField(max_length=1000, blank=True, null=True)
	screening_override_decision_factors = models.CharField(max_length=1000, blank=True, null=True)
	
	# Previous residence (rent amounts are numeric)
	other_previous_residence_address = models.CharField(max_length=1000, blank=True, null=True)
	other_previous_residence_length_of_residency = models.CharField(max_length=1000, blank=True, null=True)
	other_previous_residence_reason_for_leaving = models.CharField(max_length=1000, blank=True, null=True)
	other_previous_residence_rent_amount = models.DecimalField(max_digits=30, decimal_places=4, blank=True, null=True)
	other_previous_residence_rent_own_na = models.CharField(max_length=1000, blank=True, null=True)
	
	# Previous employment (income is numeric)
	previous_employer_address = models.CharField(max_length=1000, blank=True, null=True)
	previous_employer_name = models.CharField(max_length=1000, blank=True, null=True)
	previous_employment_estimated_annual_income = models.DecimalField(max_digits=30, decimal_places=4, blank=True, null=True)
	previous_employment_job_title = models.CharField(max_length=1000, blank=True, null=True)
	previous_employment_job_type = models.CharField(max_length=1000, blank=True, null=True)
	previous_employment_length_of_employment = models.CharField(max_length=1000, blank=True, null=True)
	
	previous_residence_address = models.CharField(max_length=1000, blank=True, null=True)
	previous_residence_length_of_residency = models.CharField(max_length=1000, blank=True, null=True)
	previous_residence_reason_for_leaving = models.CharField(max_length=1000, blank=True, null=True)
	previous_residence_rent_amount = models.DecimalField(max_digits=30, decimal_places=4, blank=True, null=True)
	previous_residence_rent_own_na = models.CharField(max_length=1000, blank=True, null=True)
	previous_residence_residence_name = models.CharField(max_length=1000, blank=True, null=True)
	
	# History flags
	has_been_evicted = models.CharField(max_length=1000, blank=True, null=True)
	has_been_sued_for_property_damages = models.CharField(max_length=1000, blank=True, null=True)
	has_been_sued_for_rent = models.CharField(max_length=1000, blank=True, null=True)
	has_broken_lease = models.CharField(max_length=1000, blank=True, null=True)
	
	class Meta:
		managed = False
		db_table = '"web_ai"."demographics"'


class RenewalTrackingOverride(models.Model):
	"""User-editable override data for renewal tracking drillthrough rows.
	Keyed by site_id_property_unit_number + lease_expiration."""
	site_id_property_unit_number = models.CharField(max_length=50)
	lease_expiration = models.DateField()
	override_offer = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
	override_pct_increase = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
	contact_1 = models.TextField(blank=True, default='')
	contact_2 = models.TextField(blank=True, default='')
	contact_3 = models.TextField(blank=True, default='')
	contact_4 = models.TextField(blank=True, default='')
	actual_offer = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
	term_chosen = models.CharField(max_length=20, blank=True, default='')
	concession = models.TextField(blank=True, default='')
	notes = models.TextField(blank=True, default='')
	renewal_decision = models.CharField(max_length=20, blank=True, default='')
	agent_assigned = models.CharField(max_length=100, blank=True, default='')
	updated_by = models.CharField(max_length=150, blank=True, default='')
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		db_table = '"web_ai"."renewal_tracking_override"'
		unique_together = ('site_id_property_unit_number', 'lease_expiration')


class RealpageActivityReport(models.Model):
	"""Raw RealPage Activity Report rows, one row per CSV line, all properties.
	property_id + property_name are parsed from the source filename
	(`{property_id}_{property_name}_Activity Report.csv`).
	Idempotent on (source_file, source_row_hash)."""
	property_id = models.IntegerField()
	property_name = models.CharField(max_length=255)
	section = models.CharField(max_length=20, blank=True, default='')
	gcard_id = models.BigIntegerField(null=True, blank=True)
	occ_status = models.CharField(max_length=50, blank=True, default='')
	unit = models.CharField(max_length=50, blank=True, default='')
	occupant_name = models.CharField(max_length=200, blank=True, default='')
	occ_address = models.TextField(blank=True, default='')
	letter_description = models.TextField(blank=True, default='')
	activity_type = models.CharField(max_length=100, blank=True, default='')
	priority = models.CharField(max_length=50, blank=True, default='')
	activity_date = models.DateField(null=True, blank=True)
	created_by = models.CharField(max_length=150, blank=True, default='')
	notes = models.TextField(blank=True, default='')
	sort_section = models.IntegerField(null=True, blank=True)
	column1 = models.IntegerField(null=True, blank=True)
	source_file = models.CharField(max_length=255)
	source_row_hash = models.CharField(max_length=64)
	loaded_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."realpage_activity_report"'


class RealpageActivityReportSyncState(models.Model):
	"""Per-file sync bookkeeping for the activity-report loader."""
	source_file = models.CharField(max_length=255, primary_key=True)
	last_sync_at = models.DateTimeField(null=True, blank=True)
	rows_read = models.IntegerField(default=0)
	rows_inserted = models.IntegerField(default=0)
	last_error = models.TextField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."realpage_activity_report_sync_state"'


class RenewalWorkbookRow(models.Model):
	"""Per-unit renewal data extracted from SharePoint monthly renewal
	workbooks. Phase 1 covers 4 properties (Cedar Park, Canyon Falls, Aiya,
	Odyssey Lake) via per-property parser classes registered in
	dashboard/renewal_workbook_parsers.py. The schema is the superset of
	what any parser can produce; missing fields are blank/None."""
	property_name = models.CharField(max_length=255)
	property_number = models.IntegerField(null=True, blank=True)
	year = models.IntegerField()
	month = models.IntegerField()
	apt = models.CharField(max_length=50, blank=True, default='')
	resident_name = models.CharField(max_length=200, blank=True, default='')
	floorplan = models.CharField(max_length=50, blank=True, default='')
	sqft = models.IntegerField(null=True, blank=True)
	move_in_date = models.DateField(null=True, blank=True)
	lease_start_date = models.DateField(null=True, blank=True)
	lease_end_date = models.DateField(null=True, blank=True)
	override_offer = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
	override_pct = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
	contact_1 = models.CharField(max_length=255, blank=True, default='')
	contact_2 = models.CharField(max_length=255, blank=True, default='')
	contact_3 = models.CharField(max_length=255, blank=True, default='')
	contact_4 = models.CharField(max_length=255, blank=True, default='')
	actual_offer = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
	term_chosen = models.CharField(max_length=20, blank=True, default='')
	concession = models.TextField(blank=True, default='')
	notes = models.TextField(blank=True, default='')
	renewal_decision = models.CharField(max_length=30, blank=True, default='')
	agent_assigned = models.CharField(max_length=150, blank=True, default='')
	source_file = models.CharField(max_length=512)
	source_sheet = models.CharField(max_length=100, blank=True, default='')
	source_row = models.IntegerField(null=True, blank=True)
	source_row_hash = models.CharField(max_length=64)
	parser_class = models.CharField(max_length=80, blank=True, default='')
	loaded_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."renewal_workbook_row"'


class RenewalWorkbookSyncState(models.Model):
	"""Per-file sync bookkeeping for the renewal-workbook loader."""
	source_file = models.CharField(max_length=512, primary_key=True)
	property_name = models.CharField(max_length=255, blank=True, default='')
	last_sync_at = models.DateTimeField(null=True, blank=True)
	rows_read = models.IntegerField(default=0)
	rows_inserted = models.IntegerField(default=0)
	last_error = models.TextField(blank=True, null=True)

	class Meta:
		managed = False
		db_table = '"web_ai"."renewal_workbook_sync_state"'


class CriticalIncident(models.Model):
	"""Stores incident reports from Leonardo (weekly Excel import).

	Raw fields map 1:1 to the 25 columns in the incoming Leonardo report.
	Computed fields replace the Excel formula columns (Z-AI) from the
	master workbook's Data tab.
	"""
	# --- Raw fields from Leonardo (columns A-Y) ---
	portfolio = models.CharField(max_length=200, blank=True, default='')
	property_name = models.CharField(max_length=200, blank=True, default='')
	property_address = models.TextField(blank=True, default='')
	incident_datetime = models.DateTimeField(null=True, blank=True)
	reported_datetime = models.DateTimeField(null=True, blank=True)
	critical_issue_type = models.CharField(max_length=100, blank=True, default='')
	is_critical_user = models.CharField(max_length=10, blank=True, default='')
	elevator_desc = models.TextField(blank=True, default='')
	plumbing_desc = models.TextField(blank=True, default='')
	roof_desc = models.TextField(blank=True, default='')
	gates_desc = models.TextField(blank=True, default='')
	pool_desc = models.TextField(blank=True, default='')
	fire_desc = models.TextField(blank=True, default='')
	safety_desc = models.TextField(blank=True, default='')
	actions_taken = models.TextField(blank=True, default='')
	next_steps_raw = models.TextField(blank=True, default='')
	point_of_contact = models.CharField(max_length=200, blank=True, default='')
	description = models.TextField(blank=True, default='')
	other_services = models.TextField(blank=True, default='')
	person_completing = models.CharField(max_length=200, blank=True, default='')
	incident_status = models.CharField(max_length=100, blank=True, default='')
	parts_arrival = models.CharField(max_length=100, blank=True, default='')
	insurance_claim = models.CharField(max_length=10, blank=True, default='')
	resolution_details = models.TextField(blank=True, default='')
	date_resolved = models.DateField(null=True, blank=True)

	# --- Computed fields (replace Excel formula columns Z-AI) ---
	is_resolved = models.BooleanField(default=False)
	state = models.CharField(max_length=2, blank=True, default='')
	combined_details = models.TextField(blank=True, default='')
	is_critical_final = models.BooleanField(default=False)
	is_critical_ai = models.BooleanField(null=True, default=None, help_text='AI-assessed criticality (None=not yet assessed)')
	ai_critical_reason = models.CharField(max_length=200, blank=True, default='', help_text='Brief AI explanation for criticality assessment')
	is_critical_override = models.BooleanField(null=True, default=None, help_text='Manual override: True=force critical, False=force not critical, None=use AI/user')
	override_by = models.CharField(max_length=100, blank=True, default='', help_text='Who set the override')
	override_at = models.DateTimeField(null=True, blank=True, help_text='When the override was set')

	# --- Metadata ---
	imported_at = models.DateTimeField(auto_now_add=True)
	import_batch = models.CharField(max_length=50, blank=True, default='')
	is_new = models.BooleanField(default=False, help_text='True for incidents added in the latest upload that were not in the prior upload')

	class Meta:
		db_table = '"web_ai"."critical_incident"'
		ordering = ['-incident_datetime']
		indexes = [
			models.Index(fields=['state']),
			models.Index(fields=['is_resolved']),
			models.Index(fields=['is_critical_final']),
			models.Index(fields=['incident_datetime']),
			models.Index(fields=['property_name']),
		]

	def __str__(self):
		return f"{self.property_name} - {self.incident_datetime}"

	@property
	def days_since_incident(self):
		"""Always-fresh days count (replaces Excel TODAY()-date formula)."""
		if self.incident_datetime:
			from datetime import date
			return (date.today() - self.incident_datetime.date()).days
		return None


class BudgetLineItem(models.Model):
	"""
	Flat budget data imported from quarterly CSV/Excel budget reports.
	Each row = one account line item for one property for one month.
	Covers 2019-2026+ with quarterly upsert updates.
	"""
	property_code = models.CharField(max_length=10, db_index=True)
	property_name = models.CharField(max_length=200)
	total_units = models.IntegerField(null=True, blank=True)
	rentable_sqft = models.IntegerField(null=True, blank=True)
	year = models.SmallIntegerField(db_index=True)
	month = models.SmallIntegerField()  # 1-12
	account_code = models.CharField(max_length=30)  # "4010", "5515.01", etc.
	account_name = models.CharField(max_length=200)  # "Gross Potential Rent"
	category = models.CharField(max_length=50)  # "Income" or "Expense"
	subcategory = models.CharField(max_length=100)  # "Rental Income", "Payroll & Benefits", etc.
	is_summary_line = models.BooleanField(default=False)  # True for "Total" / "Net" rows
	amount = models.DecimalField(max_digits=14, decimal_places=2)

	# Import metadata
	imported_at = models.DateTimeField(auto_now_add=True)
	import_batch = models.CharField(max_length=50, blank=True, default='')

	class Meta:
		db_table = '"web_ai"."budget_line_item"'
		unique_together = ('property_code', 'year', 'month', 'account_code')
		indexes = [
			models.Index(fields=['year', 'month']),
			models.Index(fields=['property_code', 'year']),
			models.Index(fields=['category']),
			models.Index(fields=['subcategory']),
		]

	def __str__(self):
		return f"{self.property_name} {self.year}-{self.month:02d} {self.account_code}"


class IncomeStatementActual(models.Model):
	"""
	Actual (not budget) income statement data, per property + month.
	Sourced from the trailing-12-month P&L CSV; loaded daily by
	import_income_statement, which upserts on
	(property_code, year, month, account_code, is_mtd) so historical
	CSVs can be replayed to backfill months without disturbing existing
	data.
	"""
	property_code = models.CharField(max_length=20, db_index=True)
	property_name = models.CharField(max_length=200, blank=True, default='')
	total_units = models.IntegerField(null=True, blank=True)
	rentable_sqft = models.IntegerField(null=True, blank=True)
	year = models.SmallIntegerField(db_index=True)
	month = models.SmallIntegerField()  # 1-12
	is_mtd = models.BooleanField(default=False)  # True for the partial current-month column
	account_code = models.CharField(max_length=30)
	account_name = models.CharField(max_length=200)
	category = models.CharField(max_length=50)
	subcategory = models.CharField(max_length=100)
	is_summary_line = models.BooleanField(default=False)
	amount = models.DecimalField(max_digits=16, decimal_places=2)

	# Import metadata
	as_of_date = models.DateField(null=True, blank=True)  # "As Of" date from the report
	imported_at = models.DateTimeField(auto_now_add=True)
	import_batch = models.CharField(max_length=50, blank=True, default='')

	class Meta:
		db_table = '"web_ai"."income_statement_actual"'
		unique_together = ('property_code', 'year', 'month', 'account_code', 'is_mtd')
		indexes = [
			models.Index(fields=['property_code']),
			models.Index(fields=['year', 'month']),
			models.Index(fields=['category']),
			models.Index(fields=['account_code']),
		]

	def __str__(self):
		mtd = ' (MTD)' if self.is_mtd else ''
		return f"Actual {self.property_code} {self.year}-{self.month:02d}{mtd} {self.account_code}"


class ComparativeBalanceSheet(models.Model):
	"""
	Comparative Balance Sheet data — per-property, current month vs prior month.
	"""
	property_code = models.CharField(max_length=20, db_index=True)
	property_name = models.CharField(max_length=200, blank=True, default='')
	total_units = models.IntegerField(null=True, blank=True)
	rentable_sqft = models.IntegerField(null=True, blank=True)
	account_code = models.CharField(max_length=30)
	account_name = models.CharField(max_length=200)
	category = models.CharField(max_length=100, blank=True, default='')
	subcategory = models.CharField(max_length=100, blank=True, default='')
	is_summary_line = models.BooleanField(default=False)
	current_month_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True)
	prior_month_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True)
	net_change = models.DecimalField(max_digits=16, decimal_places=2, null=True)
	as_of_date = models.DateField(null=True, blank=True)
	imported_at = models.DateTimeField(auto_now_add=True)
	import_batch = models.CharField(max_length=50, blank=True, default='')

	class Meta:
		db_table = '"web_ai"."comparative_balance_sheet"'
		indexes = [
			models.Index(fields=['property_code']),
			models.Index(fields=['as_of_date']),
			models.Index(fields=['category']),
			models.Index(fields=['account_code']),
		]

	def __str__(self):
		return f"BS {self.property_code} {self.account_code} as_of={self.as_of_date}"


class IncomeStatementSummary(models.Model):
	"""
	Year-over-year income statement summary (2019–2025+) with YTD comparison.
	Per-property data. One row per property per account per period.
	Imported from the 'IS Summary w/ Period Comp' CSV. Updated as needed.
	"""
	PERIOD_TYPE_CHOICES = [
		('annual', 'Full Year'),
		('ytd', 'Year To Date'),
		('prior_ytd', 'Prior Year To Date'),
	]

	property_code = models.CharField(max_length=20, db_index=True)
	property_name = models.CharField(max_length=200, blank=True, default='')
	total_units = models.IntegerField(null=True, blank=True)
	rentable_sqft = models.IntegerField(null=True, blank=True)
	account_name = models.CharField(max_length=200)
	category = models.CharField(max_length=50)  # Income, Expense, NOI, CapEx, Debt
	year = models.SmallIntegerField(db_index=True)
	period_type = models.CharField(max_length=12, choices=PERIOD_TYPE_CHOICES, default='annual')
	amount = models.DecimalField(max_digits=16, decimal_places=2)
	period_diff = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
	period_pct_var = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

	# Import metadata
	as_of_date = models.DateField(null=True, blank=True)
	imported_at = models.DateTimeField(auto_now_add=True)
	import_batch = models.CharField(max_length=50, blank=True, default='')

	class Meta:
		db_table = '"web_ai"."income_statement_summary"'
		unique_together = ('property_code', 'account_name', 'year', 'period_type')
		indexes = [
			models.Index(fields=['property_code']),
			models.Index(fields=['year', 'period_type']),
			models.Index(fields=['category']),
		]

	def __str__(self):
		return f"IS Summary {self.property_code} {self.year} ({self.period_type}) {self.account_name}"


# ─────────────────────────────────────────────────────────────
# Access Management Models
# ─────────────────────────────────────────────────────────────

class GroupAccessPolicy(models.Model):
    """Page-level access policy per group. Managed via /access-management/ UI."""
    group_name = models.CharField(max_length=100, db_index=True)
    azure_group_id = models.CharField(max_length=36, blank=True, default='')
    page_slug = models.CharField(max_length=100)
    page_label = models.CharField(max_length=200)
    page_url_prefix = models.CharField(max_length=200, blank=True, default='')
    is_allowed = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."group_access_policy"'
        unique_together = ('group_name', 'page_slug')
        ordering = ['group_name', 'page_slug']

    def __str__(self):
        return f"{self.group_name} → {self.page_slug} ({'allow' if self.is_allowed else 'deny'})"


class UserAccessOverride(models.Model):
    """Per-email grant or deny override on top of group-level policies."""
    OVERRIDE_CHOICES = [('grant', 'Grant'), ('deny', 'Deny')]

    email = models.EmailField(db_index=True)
    page_slug = models.CharField(max_length=100)
    page_label = models.CharField(max_length=200, blank=True, default='')
    override_type = models.CharField(max_length=10, choices=OVERRIDE_CHOICES)
    added_by = models.EmailField(blank=True, default='')
    added_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True, default='')

    class Meta:
        db_table = '"web_ai"."user_access_override"'
        unique_together = ('email', 'page_slug')
        ordering = ['email', 'page_slug']

    def __str__(self):
        return f"{self.email} → {self.page_slug} ({self.override_type})"


class BudgetBuilderEntry(models.Model):
    """User-entered budget values for the Budget Builder tab (next-year planning)."""
    # Stores the frontend's prop.id slug (e.g. "the_residences_at_escaya"), not a
    # numeric property_code. Sized to fit long property-name slugs.
    property_code = models.CharField(max_length=200)
    year = models.IntegerField()
    account_name = models.CharField(max_length=255)
    month = models.IntegerField()       # 1–12
    value = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.EmailField(blank=True, default='')

    class Meta:
        db_table = '"web_ai"."budget_builder_entry"'
        unique_together = ('property_code', 'year', 'account_name', 'month')
        ordering = ['property_code', 'year', 'account_name', 'month']

    def __str__(self):
        return f"{self.property_code} {self.year} {self.account_name} M{self.month}: {self.value}"


class AccessChangeLog(models.Model):
    """Audit trail for all access management changes."""
    changed_by = models.EmailField()
    action = models.CharField(max_length=50)
    target_type = models.CharField(max_length=10)  # 'group' or 'email'
    target = models.CharField(max_length=200)
    page_slug = models.CharField(max_length=100, blank=True, default='')
    page_label = models.CharField(max_length=200, blank=True, default='')
    timestamp = models.DateTimeField(auto_now_add=True)
    details = models.JSONField(default=dict)

    class Meta:
        db_table = '"web_ai"."access_change_log"'
        ordering = ['-timestamp']

    def __str__(self):
        return f"[{self.timestamp:%Y-%m-%d %H:%M}] {self.changed_by} {self.action} {self.target_type}:{self.target}"


class MarketRentResearch(models.Model):
    """Cached weekly market rent research per property, generated by AI."""
    property_number = models.IntegerField()
    property_name = models.CharField(max_length=200)
    city = models.CharField(max_length=100, blank=True, default='')
    state = models.CharField(max_length=2, blank=True, default='')
    # AI-generated markdown with competitor tables
    research_markdown = models.TextField()
    # Structured competitor data with source URLs
    competitors = models.JSONField(default=list)
    # Our property's snapshot data at time of research
    our_units = models.IntegerField(default=0)
    our_occupancy = models.FloatField(default=0)
    our_eff_rent = models.FloatField(default=0)
    our_mkt_rent = models.FloatField(default=0)
    # Timestamps
    researched_at = models.DateTimeField(auto_now_add=True)
    valid_until = models.DateTimeField(help_text='Next Sunday 2:00am CT')

    class Meta:
        db_table = '"web_ai"."market_rent_research"'
        ordering = ['-researched_at']
        indexes = [
            models.Index(fields=['property_number', '-researched_at']),
        ]

    def __str__(self):
        return f"{self.property_name} ({self.researched_at:%Y-%m-%d})"


# ─────────────────────────────────────────────────────────────
# Expense Management Models
# ─────────────────────────────────────────────────────────────

class ExpenseUserRole(models.Model):
    """Maps a Django auth User to an expense-system role, optionally scoped to properties."""
    ROLE_CHOICES = [
        ('employee', 'Employee'),
        ('manager', 'Manager'),
        ('finance_admin', 'Finance Admin'),
    ]
    user = models.OneToOneField(
        'auth.User',
        on_delete=models.CASCADE,
        related_name='expense_role',
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='employee')
    # JSON list of property_number integers this manager is scoped to
    scoped_property_numbers = models.JSONField(default=list, blank=True)
    # If True, manager/admin sees ALL properties (always True for finance_admin)
    all_properties = models.BooleanField(default=False)
    # Self-service profile fields collected via Spend Smart.
    # home_address: free-form mailing address, used to subtract commute miles
    # on a Mileage line item. Populated by the first-time Mileage prompt
    # (see P2.5 / P3.7 in spend-smart-linh-alignment plan).
    # cell_phone: E.164 / Twilio-format. Captured silently by the SMS
    # handler the first time a user texts in.
    home_address = models.CharField(max_length=255, blank=True, default='')
    cell_phone = models.CharField(max_length=32, blank=True, default='')
    # Approver override: if set, this user explicitly takes the place of the
    # auto-derived direct supervisor (from OllyEmployee.supervisor_name).
    # Used when the supervisor is on extended leave, the report is project-
    # specific, or HR data is stale. Falls back to supervisor lookup if blank.
    approver_override = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='approver_for',
    )
    added_by = models.EmailField(blank=True, default='')
    added_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_user_role"'

    def __str__(self):
        return f"{self.user.email} → {self.role}"

    def can_see_property(self, property_number):
        if self.all_properties or self.role == 'finance_admin':
            return True
        return int(property_number) in (self.scoped_property_numbers or [])


class ExpenseAllocationTemplate(models.Model):
    """A named property-allocation template the user can re-apply when
    splitting a line item. Replaces the prior in-memory useState templates
    so saved splits persist across sessions and devices.

    Each template stores a list of {property, pct} entries. The property
    string is the same "code - name" format the UI uses everywhere.
    """
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE, related_name='alloc_templates')
    name = models.CharField(max_length=100)
    # allocations: list of {"property": "124 - 75 West", "pct": 50}
    allocations = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_alloc_template"'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['user', 'name'], name='uniq_user_template_name'),
        ]

    def __str__(self):
        return f"{self.user.email}: {self.name}"


class ExpenseCustomField(models.Model):
    """Admin-defined custom field that can be required/optional on expense
    line items or full reports. Modeled on Navan's "Fields" system. Allows
    Accounting to add fields (e.g. Trip Purpose, Bill to Client, Project)
    without code changes.

    Field values are stored in ExpenseCustomFieldValue, keyed by either an
    Expense or an ExpenseReport. The `erp_mapping` field is metadata for
    downstream ERP sync — not used in-app today.
    """
    FIELD_TYPES = [
        ('text', 'Free text'),
        ('list', 'Dropdown (allowed values)'),
        ('number', 'Number'),
        ('date', 'Date'),
    ]
    APPLIES_TO = [
        ('expense_line', 'Each expense line item'),
        ('report', 'The expense report as a whole'),
    ]
    key = models.SlugField(max_length=64, unique=True)
    label = models.CharField(max_length=120)
    field_type = models.CharField(max_length=16, choices=FIELD_TYPES, default='text')
    applies_to = models.CharField(max_length=20, choices=APPLIES_TO, default='expense_line')
    is_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=100)
    # For field_type='list', the list of allowed string values.
    allowed_values = models.JSONField(default=list, blank=True)
    # Optional: name of the corresponding ERP field for downstream sync.
    erp_mapping = models.CharField(max_length=120, blank=True, default='')
    help_text = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_custom_field"'
        ordering = ['sort_order', 'label']

    def __str__(self):
        return f'{self.label} ({self.key})'


class ExpenseCustomFieldValue(models.Model):
    """A user-entered value for one ExpenseCustomField on one entity.
    Exactly one of (expense, report) is non-null per row; uniqueness is
    enforced by (field, expense) and (field, report).
    """
    field = models.ForeignKey(ExpenseCustomField, on_delete=models.CASCADE, related_name='values')
    expense = models.ForeignKey(
        'Expense', on_delete=models.CASCADE, null=True, blank=True,
        related_name='custom_field_values',
    )
    report = models.ForeignKey(
        'ExpenseReport', on_delete=models.CASCADE, null=True, blank=True,
        related_name='custom_field_values',
    )
    value = models.TextField(blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_custom_field_value"'
        constraints = [
            models.UniqueConstraint(
                fields=['field', 'expense'],
                condition=models.Q(expense__isnull=False),
                name='uniq_field_expense',
            ),
            models.UniqueConstraint(
                fields=['field', 'report'],
                condition=models.Q(report__isnull=False),
                name='uniq_field_report',
            ),
        ]

    def __str__(self):
        target = f'expense {self.expense_id}' if self.expense_id else f'report {self.report_id}'
        return f'{self.field.key}={self.value!r} on {target}'


class ExpenseTrip(models.Model):
    """A user-owned container that groups multiple ExpenseReports tied to
    the same trip (e.g. "Austin property visit Jun 1-7, 2026"). Per Linh's
    2026-06-08 call: "I should group all of my expenses related to the
    Texas trip together — meals, gas, hotel, mileage all on one trip."

    A Trip can hold zero or more ExpenseReports (mileage report + meals
    report + lodging receipts all bind to one Trip). Reports are the unit
    of approval; Trips are the unit of organization.
    """
    submitted_by = models.ForeignKey(
        'auth.User', on_delete=models.PROTECT, related_name='expense_trips'
    )
    name = models.CharField(max_length=200)
    purpose = models.TextField(blank=True, default='')
    destination = models.CharField(max_length=255, blank=True, default='')
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_trip"'
        ordering = ['-start_date', '-created_at']

    def __str__(self):
        return f'{self.name} ({self.start_date}–{self.end_date})'


class ExpenseReport(models.Model):
    """Groups multiple expense line items into a single submission."""
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('pending', 'Pending Approval'),
        ('info_requested', 'Info Requested'),    # approver asked submitter for more info
        ('awaiting_receipt', 'Awaiting Receipt'),  # approver flagged missing receipt(s)
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('withdrawn', 'Withdrawn'),
        ('paid', 'Paid'),
    ]
    report_number = models.CharField(max_length=20, unique=True, db_index=True)
    submitted_by = models.ForeignKey(
        'auth.User', on_delete=models.PROTECT, related_name='expense_reports'
    )
    # Optional: this report belongs to a multi-report Trip container.
    # When set, the Trip groups all reports for one journey (mileage report
    # + lodging report + per-diem report) into one logical bundle.
    trip = models.ForeignKey(
        ExpenseTrip, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='reports',
    )
    title = models.CharField(max_length=255)
    purpose = models.TextField(blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    approver_note = models.TextField(blank=True, default='')
    reviewed_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reviewed_expense_reports',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    paid_date = models.DateField(null=True, blank=True)
    paid_reference = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_report"'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.report_number}: {self.title}"

    @property
    def total_amount(self):
        return self.expenses.aggregate(t=models.Sum('amount'))['t'] or 0


class Expense(models.Model):
    """A single expense line item. Can be standalone or attached to an ExpenseReport."""
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('pending', 'Pending Approval'),
        ('info_requested', 'Info Requested'),
        ('awaiting_receipt', 'Awaiting Receipt'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('withdrawn', 'Withdrawn'),
        ('paid', 'Paid'),
    ]
    CATEGORY_CHOICES = [
        ('travel', 'Travel & Transportation'),
        ('meals', 'Meals & Entertainment'),
        ('office', 'Office Supplies'),
        ('marketing', 'Marketing & Advertising'),
        ('maintenance', 'Maintenance & Repairs'),
        ('professional', 'Professional Services'),
        ('technology', 'Technology & Software'),
        ('perdiem', 'Per Diem'),
        ('mileage', 'Mileage'),
        ('other', 'Other'),
    ]

    expense_number = models.CharField(max_length=20, unique=True, db_index=True)
    report = models.ForeignKey(
        ExpenseReport, on_delete=models.CASCADE,
        null=True, blank=True, related_name='expenses',
    )
    submitted_by = models.ForeignKey(
        'auth.User', on_delete=models.PROTECT, related_name='submitted_expenses'
    )
    property_number = models.IntegerField(null=True, blank=True)
    property_name = models.CharField(max_length=255, blank=True, default='')
    category = models.CharField(max_length=100, choices=CATEGORY_CHOICES)
    expense_type = models.CharField(max_length=20, blank=True, default='standard',
        choices=[('standard', 'Standard'), ('perdiem', 'Per Diem'), ('mileage', 'Mileage')])
    vendor = models.CharField(max_length=255, blank=True, default='')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    expense_date = models.DateField()
    description = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    approver_note = models.TextField(blank=True, default='')
    reviewed_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reviewed_expenses',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    # Split expense fields
    is_split = models.BooleanField(default=False)
    split_group_key = models.CharField(max_length=50, blank=True, default='', db_index=True)
    split_total_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    split_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    # Mileage fields
    mileage_miles = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    mileage_rate = models.DecimalField(max_digits=5, decimal_places=3, null=True, blank=True)
    mileage_origin = models.CharField(max_length=255, blank=True, default='')
    mileage_destination = models.CharField(max_length=255, blank=True, default='')

    # Per diem fields
    perdiem_city = models.CharField(max_length=255, blank=True, default='')
    perdiem_state = models.CharField(max_length=2, blank=True, default='')
    perdiem_days = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    perdiem_daily_rate = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    submitted_at = models.DateTimeField(null=True, blank=True)
    gl_code = models.CharField(max_length=50, blank=True, default='')
    paid_date = models.DateField(null=True, blank=True)
    paid_reference = models.CharField(max_length=255, blank=True, default='')

    # Cost-allocation / Navan-parity fields. These drive the GL journal export
    # (department -> DEPT_ID, the OMM-vs-property split via subsidiary/legal
    # entity) and policy/reporting. Most are optional and can derive from the
    # property; participants/trip_* are usually manual.
    department = models.CharField(max_length=100, blank=True, default='')
    cost_center = models.CharField(max_length=100, blank=True, default='')
    region = models.CharField(max_length=100, blank=True, default='')
    subsidiary = models.CharField(max_length=100, blank=True, default='')
    legal_entity = models.CharField(max_length=100, blank=True, default='')
    trip_name = models.CharField(max_length=255, blank=True, default='')
    trip_purpose = models.TextField(blank=True, default='')
    participants = models.TextField(blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense"'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['submitted_by', 'status']),
            models.Index(fields=['property_number', 'status']),
            models.Index(fields=['expense_date']),
        ]

    def __str__(self):
        return f"{self.expense_number}: {self.get_category_display()} ${self.amount}"


class ExpenseAttachment(models.Model):
    """Receipt or supporting file attached to an expense."""
    expense = models.ForeignKey(
        Expense, on_delete=models.CASCADE, related_name='attachments'
    )
    file = models.FileField(upload_to='expense_receipts/%Y/%m/')
    original_filename = models.CharField(max_length=255)
    file_size = models.IntegerField(default=0)
    content_type = models.CharField(max_length=100, blank=True, default='')
    uploaded_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."expense_attachment"'

    def __str__(self):
        return f"{self.original_filename} → {self.expense.expense_number}"


class UnassignedReceipt(models.Model):
    """Receipt captured (typically via SMS) that isn't yet attached to an Expense.

    Lives in the user's "Unassigned Receipts" inbox until they claim it for a
    new line item on a Spend Smart expense report. On claim, an
    ExpenseAttachment is created pointing at a copy of these bytes under
    expense_receipts/ and this row is deleted.
    """
    user = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE, related_name='unassigned_receipts'
    )
    file = models.FileField(upload_to='unassigned_receipts/%Y/%m/')
    original_filename = models.CharField(max_length=255)
    file_size = models.IntegerField(default=0)
    content_type = models.CharField(max_length=100, blank=True, default='')
    # 'sms' | 'manual_upload' | 'email'
    source = models.CharField(max_length=20, default='sms')
    # OCR-extracted metadata so the picker can show meaningful rows
    vendor = models.CharField(max_length=255, blank=True, default='')
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    expense_date = models.DateField(null=True, blank=True)
    description = models.CharField(max_length=500, blank=True, default='')
    category = models.CharField(max_length=30, blank=True, default='other')
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."unassigned_receipt"'
        ordering = ['-received_at']

    def __str__(self):
        return f"UnassignedReceipt#{self.pk} ({self.original_filename}) → {self.user.email}"


class ExpenseComment(models.Model):
    """Threaded comment on an expense or report."""
    expense = models.ForeignKey(
        Expense, on_delete=models.CASCADE, null=True, blank=True,
        related_name='db_comments',
    )
    report = models.ForeignKey(
        ExpenseReport, on_delete=models.CASCADE, null=True, blank=True,
        related_name='db_comments',
    )
    author = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."expense_comment"'
        ordering = ['created_at']

    def __str__(self):
        target = self.expense or self.report
        return f"{self.author.email} on {target}"


class ExpenseAuditLog(models.Model):
    """Immutable audit trail for all expense actions."""
    expense = models.ForeignKey(
        Expense, on_delete=models.CASCADE, null=True, blank=True,
        related_name='audit_entries',
    )
    report = models.ForeignKey(
        ExpenseReport, on_delete=models.CASCADE, null=True, blank=True,
        related_name='audit_entries',
    )
    # submitted, approved, rejected, withdrawn, resubmitted, comment_added, role_assigned
    action = models.CharField(max_length=50)
    actor = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    note = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."expense_audit_log"'
        ordering = ['created_at']

    def __str__(self):
        target = self.expense or self.report
        return f"[{self.created_at:%Y-%m-%d %H:%M}] {self.actor.email} {self.action} on {target}"


class ExpenseTemplate(models.Model):
    """Saved expense template for quick form pre-fill."""
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE, related_name='expense_templates'
    )
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=20)
    description = models.TextField(blank=True, default='')
    property_name = models.CharField(max_length=255, blank=True, default='')
    property_number = models.IntegerField(null=True, blank=True)
    gl_code = models.CharField(max_length=50, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."expense_template"'
        ordering = ['name']

    def __str__(self):
        return f"{self.name} ({self.category}) by {self.created_by.email}"


class ExpenseGLAccount(models.Model):
    """General ledger account for expense classification and export."""
    code = models.CharField(max_length=50, unique=True, db_index=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    account_type = models.CharField(max_length=50, blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_gl_account"'
        ordering = ['code']

    def __str__(self):
        return f"{self.code} — {self.name}"


class ExpenseGLPattern(models.Model):
    """Anonymized historical merchant/category -> GL coding patterns.

    Seeds Olly's GL suggestions from real approved data instead of brittle
    hand-written regexes. Two flavors per `match_type`:
      - 'merchant': normalized merchant name -> GL  (specific signal)
      - 'mcc':      merchant-category slug -> GL     (coarse fallback signal)

    Rows are AGGREGATED and PII-free: no cardholder name/email, amount, date,
    or receipt URL is ever stored — only the match key, the GL it was coded
    to, a frequency, a derived confidence, and one genericized sample
    description. `source` distinguishes the one-time Navan migration corpus
    from the self-learning loop that folds in approved Spend Smart expenses
    after the July 2026 cutover.
    """
    MATCH_TYPES = [('merchant', 'Merchant name'), ('mcc', 'Merchant category')]

    match_type = models.CharField(max_length=10, choices=MATCH_TYPES, db_index=True)
    match_key = models.CharField(max_length=255, db_index=True)
    gl_code = models.CharField(max_length=50)
    gl_name = models.CharField(max_length=255, blank=True, default='')
    category = models.CharField(max_length=100, blank=True, default='')
    sample_description = models.CharField(max_length=255, blank=True, default='')
    frequency = models.IntegerField(default=1)
    confidence = models.FloatField(default=1.0)
    source = models.CharField(max_length=40, default='navan_2026_03', db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_gl_pattern"'
        unique_together = [('match_type', 'match_key', 'gl_code', 'source')]
        ordering = ['match_type', 'match_key', '-frequency']

    def __str__(self):
        return f"{self.match_type}:{self.match_key} → {self.gl_code} ({self.frequency}x)"


class ExpenseApproverAssignment(models.Model):
    """Manual expense-approver override, set from the Approval Tree page.

    Keyed by EMAIL (not a User FK) on purpose: most employees won't have a
    Django login until the in-house launch, but approvers need to be assignable
    now. The approval router (expense_email._supervisor_user_for) consults this
    first and resolves approver_email -> User at routing time, so an assignment
    made today takes effect automatically once that approver logs in.
    """
    submitter_email = models.CharField(max_length=255, unique=True, db_index=True)
    approver_email = models.CharField(max_length=255)
    approver_name = models.CharField(max_length=255, blank=True, default='')
    assigned_by = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_approver_assignment"'

    def __str__(self):
        return f"{self.submitter_email} -> {self.approver_email}"


class ExpenseCategory(models.Model):
    """Dynamic expense category, replaces hardcoded CATEGORY_CHOICES."""
    slug = models.SlugField(max_length=30, unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)
    default_gl_account = models.ForeignKey(
        ExpenseGLAccount, on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_category"'
        ordering = ['sort_order', 'name']

    def __str__(self):
        return self.name


class ExpenseExportMapping(models.Model):
    """Maps a category + optional property to a GL account for export."""
    category = models.ForeignKey(ExpenseCategory, on_delete=models.CASCADE)
    property_number = models.IntegerField(null=True, blank=True)
    gl_account = models.ForeignKey(ExpenseGLAccount, on_delete=models.CASCADE)
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_export_mapping"'
        unique_together = [('category', 'property_number')]

    def __str__(self):
        prop = f" @ {self.property_number}" if self.property_number else " (all)"
        return f"{self.category.slug}{prop} → {self.gl_account.code}"


class ExpenseApprovalSettings(models.Model):
    """Singleton-style approval workflow configuration."""
    key = models.CharField(max_length=50, unique=True, default='default')
    auto_approve_limit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    manager_approve_limit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    require_receipt_above = models.DecimalField(max_digits=10, decimal_places=2, default=25)
    require_description_min_length = models.IntegerField(default=0)
    updated_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."expense_approval_settings"'

    def __str__(self):
        return f"Approval Settings ({self.key})"


class ExpenseActionToken(models.Model):
    """One-time token for approving/rejecting from email."""
    token = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE)
    action = models.CharField(max_length=10)  # 'approve' or 'reject'
    entity_type = models.CharField(max_length=10)  # 'expense' or 'report'
    entity_pk = models.IntegerField()
    used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = '"web_ai"."expense_action_token"'

    def __str__(self):
        return f"{self.action} {self.entity_type}:{self.entity_pk} by {self.user}"


class ExpenseDelegation(models.Model):
    """Temporary delegation of approval authority (out of office)."""
    delegator = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE, related_name='expense_delegations_out'
    )
    delegate = models.ForeignKey(
        'auth.User', on_delete=models.CASCADE, related_name='expense_delegations_in'
    )
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."expense_delegation"'

    def __str__(self):
        return f"{self.delegator} → {self.delegate} ({self.start_date} to {self.end_date})"


class SiteVisit(models.Model):
    """Tracks site visits to properties, with optional Outlook calendar integration."""
    VISIT_TYPE_CHOICES = [
        ('Routine', 'Routine'),
        ('Follow-up', 'Follow-up'),
        ('Audit', 'Audit'),
        ('Move-in Inspection', 'Move-in Inspection'),
        ('Other', 'Other'),
    ]
    SOURCE_CHOICES = [
        ('outlook_pull', 'Outlook Pull'),
        ('manual_form', 'Manual Form'),
        ('ip_match', 'Entra Sign-In IP Match'),
    ]

    property_number = models.IntegerField()
    property_name = models.CharField(max_length=255)
    visit_date = models.DateTimeField()
    visit_end_date = models.DateTimeField(null=True, blank=True)
    is_all_day = models.BooleanField(default=False)
    visit_type = models.CharField(max_length=30, choices=VISIT_TYPE_CHOICES, default='Routine')
    notes = models.TextField(blank=True, default='')
    regional_manager = models.CharField(max_length=255)
    regional_manager_email = models.CharField(max_length=255)
    outlook_event_id = models.CharField(max_length=512, unique=True, blank=True, null=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default='manual_form')
    last_synced_at = models.DateTimeField(null=True, blank=True)
    deleted_in_outlook = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        'auth.User', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='site_visits'
    )

    class Meta:
        db_table = '"web_ai"."site_visit"'
        ordering = ['-visit_date']
        indexes = [
            models.Index(fields=['regional_manager_email', 'visit_date']),
        ]

    def __str__(self):
        return f"Site Visit: {self.property_name} on {self.visit_date:%Y-%m-%d}"


class SiteVisitDay(models.Model):
    """Derived per-day fact table — one row per (RM, property, date)
    covered by a SiteVisit. Powers cadence counters and 'days in field'."""
    visit = models.ForeignKey(SiteVisit, on_delete=models.CASCADE, related_name='days')
    regional_manager_email = models.CharField(max_length=255)
    property_code = models.IntegerField()
    visit_date_only = models.DateField()

    class Meta:
        db_table = '"web_ai"."site_visit_day"'
        unique_together = ('regional_manager_email', 'property_code', 'visit_date_only')
        indexes = [
            models.Index(fields=['property_code', 'visit_date_only']),
            models.Index(fields=['regional_manager_email', 'visit_date_only']),
        ]


class SiteVisitRedList(models.Model):
    """Red Property List — properties Wade has flagged for elevated cadence.
    Effective-dated so historical compliance can be reconstructed."""
    property_code = models.IntegerField()
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    added_by = models.CharField(max_length=255)
    source_note = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."site_visit_red_list"'
        indexes = [
            models.Index(fields=['property_code', 'effective_from']),
        ]


class SiteVisitRedListAudit(models.Model):
    """Audit log for Red List changes — who added/removed which property when."""
    red_list_id = models.BigIntegerField(null=True, blank=True)
    action = models.CharField(max_length=20)
    changed_by = models.CharField(max_length=255)
    changed_at = models.DateTimeField(auto_now_add=True)
    before_json = models.JSONField(null=True, blank=True)
    after_json = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."site_visit_red_list_audit"'


class SiteVisitUnmatched(models.Model):
    """Calendar events whose subject couldn't be matched to a property.
    Surfaces in admin Unmatched Events tab so Theresa can create aliases."""
    outlook_event_id = models.CharField(max_length=512, unique=True)
    regional_manager_email = models.CharField(max_length=255)
    raw_subject = models.TextField()
    start_dt = models.DateTimeField(null=True, blank=True)
    end_dt = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    # Admin-marked "not a real site visit" (e.g. Pack 2 Interviews, DD Support).
    # Kept in the table so the sync's upsert is a no-op next time it sees the
    # same outlook_event_id — prevents the row from coming back after delete.
    ignored = models.BooleanField(default=False)
    ignored_at = models.DateTimeField(null=True, blank=True)
    ignored_by = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        db_table = '"web_ai"."site_visit_unmatched"'


class SiteVisitAlias(models.Model):
    """Maps free-text subject fragments (after stripping 'Site Visit -') to a
    specific property_code. Used by the matcher when strict-regex and fuzzy
    name match both miss."""
    alias_text = models.CharField(max_length=255, unique=True)
    property_code = models.IntegerField()
    created_by = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."site_visit_alias"'


class SiteVisitAliasAudit(models.Model):
    """Audit log for alias additions/removals."""
    alias_id = models.BigIntegerField(null=True, blank=True)
    action = models.CharField(max_length=20)
    changed_by = models.CharField(max_length=255)
    changed_at = models.DateTimeField(auto_now_add=True)
    before_json = models.JSONField(null=True, blank=True)
    after_json = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."site_visit_alias_audit"'


class SiteVisitCadenceRule(models.Model):
    """The 2026 Travel & Site Visit Expectations matrix. Editable from /site-visit/
    Cadence Rules admin tab. Two rule shapes: count-based (expected_count) for
    most rows, portfolio-pct (portfolio_pct) for President-standard.
    A CHECK constraint at the DB level enforces exactly-one-non-null."""
    ROLE_CHOICES = [
        ('President', 'President'),
        ('SVP', 'Senior VP'),
        ('RVP', 'Regional VP'),
        ('RM', 'Regional Manager'),
        ('BM', 'Business Manager'),
    ]
    STATUS_CHOICES = [
        ('standard', 'Standard'),
        ('red', 'Red Property'),
    ]

    role = models.CharField(max_length=50, choices=ROLE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES)
    expectation = models.CharField(max_length=100)
    period_days = models.IntegerField()
    expected_count = models.IntegerField(null=True, blank=True)
    portfolio_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    notes = models.TextField(null=True, blank=True)
    updated_by = models.CharField(max_length=255, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."site_visit_cadence_rule"'
        unique_together = ('role', 'status')


class SiteVisitCadenceAudit(models.Model):
    """Audit log for cadence rule edits."""
    rule_id = models.BigIntegerField(null=True, blank=True)
    changed_by = models.CharField(max_length=255)
    changed_at = models.DateTimeField(auto_now_add=True)
    before_json = models.JSONField(null=True, blank=True)
    after_json = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."site_visit_cadence_audit"'


class SiteVisitSyncState(models.Model):
    """Per-RM sync watermark + last error. One row per email."""
    regional_manager_email = models.CharField(max_length=255, primary_key=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    events_ingested = models.IntegerField(default=0)
    last_error = models.TextField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."site_visit_sync_state"'


class EntraSignInLog(models.Model):
    """Microsoft Entra ID interactive sign-in events for tracked leaders
    (RM / RVP / SVP). Pulled daily from Graph /auditLogs/signIns by the
    sync_entra_signins command. The external IP of each sign-in is later
    matched against PropertyExternalIP to infer on-site visits.

    Upsert key is `sign_in_id` = the Graph signIn resource `id` (a GUID).
    Verified live 2026-06-17: the resource exposes `id`, not `requestId`.
    """
    sign_in_id = models.CharField(max_length=64, unique=True)  # Graph signIn.id
    user_principal_name = models.CharField(max_length=255, blank=True, default='')
    user_email = models.CharField(max_length=255, blank=True, default='')
    user_aad_id = models.CharField(max_length=64, blank=True, default='')
    display_name = models.CharField(max_length=255, blank=True, default='')
    signin_datetime = models.DateTimeField()  # createdDateTime, UTC
    application = models.CharField(max_length=255, blank=True, default='')
    ip_address = models.CharField(max_length=64, blank=True, default='')
    city = models.CharField(max_length=128, blank=True, default='')
    state = models.CharField(max_length=128, blank=True, default='')
    country = models.CharField(max_length=128, blank=True, default='')
    status_error_code = models.IntegerField(null=True, blank=True)  # 0 = success
    is_interactive = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."entra_signin_log"'
        ordering = ['-signin_datetime']
        indexes = [
            models.Index(fields=['user_email', 'signin_datetime']),
            models.Index(fields=['ip_address']),
        ]

    def __str__(self):
        return f"SignIn: {self.user_email} @ {self.ip_address} on {self.signin_datetime:%Y-%m-%d}"


class PropertyExternalIP(models.Model):
    """Per-workstation rows from the weekly System Information Report. Each
    property's devices egress through a known External IP Address; that IP is
    the join key against EntraSignInLog. `site_name` is resolved to a numeric
    `property_code` via site_visit_matcher.resolve_property at import time.

    This is a full snapshot table — the importer TRUNCATEs and reloads it each
    weekly run, so there is no natural unique key on raw device rows.
    """
    device_name = models.CharField(max_length=255, blank=True, default='')
    site_name = models.CharField(max_length=255, blank=True, default='')  # raw 'Site Name' from CSV
    property_code = models.IntegerField(null=True, blank=True)  # resolved; null if unmatched
    internal_ip = models.CharField(max_length=128, blank=True, default='')
    external_ip = models.CharField(max_length=64, blank=True, default='')
    system_domain_role = models.CharField(max_length=128, blank=True, default='')
    last_check_date = models.DateField(null=True, blank=True)
    import_batch = models.CharField(max_length=50, blank=True, default='')
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."property_external_ip"'
        indexes = [
            models.Index(fields=['external_ip']),
            models.Index(fields=['property_code']),
        ]

    def __str__(self):
        return f"{self.site_name} ({self.property_code}) -> {self.external_ip}"


# ═══════════════════════════════════════════════════════════════════════
# Olly AI Memory System
# ═══════════════════════════════════════════════════════════════════════

class OllyConversation(models.Model):
    """Stores every AI chat session for learning and audit trail."""
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE, related_name='olly_conversations')
    mode = models.CharField(max_length=20, default='chat')  # chat, agent, voice
    page = models.CharField(max_length=50, default='overview')  # which page the conversation happened on
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    summary = models.TextField(blank=True, default='')  # AI-generated summary of the conversation
    as_of_date = models.DateField(null=True, blank=True)  # page context date
    state_filter = models.CharField(max_length=10, blank=True, default='')

    class Meta:
        db_table = '"web_ai"."olly_conversation"'
        ordering = ['-started_at']

    def __str__(self):
        return f"Conversation #{self.pk} by {self.user} at {self.started_at:%Y-%m-%d %H:%M}"


class OllyMessage(models.Model):
    """Individual messages within a conversation."""
    ROLE_CHOICES = [('user', 'User'), ('assistant', 'Assistant')]
    conversation = models.ForeignKey(OllyConversation, on_delete=models.CASCADE, related_name='messages')
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    is_voice = models.BooleanField(default=False)  # was this a voice message?
    tokens_used = models.IntegerField(default=0)

    class Meta:
        db_table = '"web_ai"."olly_message"'
        ordering = ['created_at']

    def __str__(self):
        return f"{self.role}: {self.content[:80]}..."


class OllyKnowledge(models.Model):
    """Company-wide knowledge that Olly learns from conversations.

    Examples:
    - "Sundance Creek was re-coded from 131 to 140 in the source system"
    - "LivCor properties migrated to Yardi in June 2025"
    - "Theresa prefers occupancy and delinquency focus"
    - "Monthly board meetings happen on the 15th"
    """
    CATEGORY_CHOICES = [
        ('company', 'Company Knowledge'),       # facts about the company
        ('process', 'Business Process'),         # how things work
        ('preference', 'User Preference'),       # how someone likes things
        ('correction', 'Data Correction'),       # corrections to common mistakes
        ('terminology', 'Company Terminology'),  # internal terms and definitions
        ('contact', 'People & Contacts'),        # who does what
        ('property', 'Property Knowledge'),      # property-specific facts
    ]

    category = models.CharField(max_length=100, choices=CATEGORY_CHOICES)
    title = models.CharField(max_length=255)  # short label
    content = models.TextField()  # the actual knowledge
    source_user = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True)
    source_conversation = models.ForeignKey(OllyConversation, on_delete=models.SET_NULL, null=True, blank=True)
    confidence = models.FloatField(default=1.0)  # 0-1, how confident Olly is in this knowledge
    times_referenced = models.IntegerField(default=0)  # how often this has been used in responses
    is_active = models.BooleanField(default=True)  # can be deactivated if wrong
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."olly_knowledge"'
        ordering = ['-updated_at']

    def __str__(self):
        return f"[{self.category}] {self.title}"


class OllyUserProfile(models.Model):
    """Per-user preferences and patterns that Olly learns over time."""
    user = models.OneToOneField('auth.User', on_delete=models.CASCADE, related_name='olly_profile')
    preferred_detail_level = models.CharField(max_length=20, default='concise',
        choices=[('concise', 'Concise'), ('detailed', 'Detailed'), ('executive', 'Executive Summary')])
    preferred_metrics = models.JSONField(default=list, blank=True)  # ['occupancy', 'delinquency']
    common_questions = models.JSONField(default=list, blank=True)   # frequently asked topics
    communication_style = models.TextField(blank=True, default='')  # notes about how they like responses
    total_conversations = models.IntegerField(default=0)
    total_messages = models.IntegerField(default=0)
    last_active = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."olly_user_profile"'

    def __str__(self):
        return f"Olly Profile: {self.user.get_full_name() or self.user.username}"


class OllyEmployee(models.Model):
    """Employee directory imported from Z:\\BI_Employees\\EmployeeListing.csv.

    Updated daily. Used by Olly to answer questions about staff, contacts, org structure.
    """
    employee_number = models.CharField(max_length=20, unique=True)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    preferred_name = models.CharField(max_length=100, blank=True, default='')
    email = models.CharField(max_length=255, blank=True, default='')
    job_title = models.CharField(max_length=255, blank=True, default='')
    employment_status = models.CharField(max_length=30, default='Active')  # Active, Terminated, Leave of absence
    supervisor_name = models.CharField(max_length=255, blank=True, default='')
    property_code = models.CharField(max_length=20, blank=True, default='')  # Org Level 4 Code
    property_name = models.CharField(max_length=255, blank=True, default='')  # Org Level 4
    hire_date = models.DateField(null=True, blank=True)
    original_hire_date = models.DateField(null=True, blank=True)
    termination_date = models.DateField(null=True, blank=True)
    tenure_years = models.FloatField(null=True, blank=True)  # Last Hire Years
    birth_date = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."olly_employee"'
        ordering = ['last_name', 'first_name']
        indexes = [
            models.Index(fields=['employment_status']),
            models.Index(fields=['property_code']),
            models.Index(fields=['property_name']),
        ]

    def __str__(self):
        return f"{self.first_name} {self.last_name} - {self.job_title} ({self.employment_status})"

    @property
    def full_name(self):
        return f"{self.preferred_name or self.first_name} {self.last_name}"


class OllyAccessTier(models.Model):
    """Controls which AI experience each user gets.

    Tiers:
    - none:  No AI access at all
    - panel: Old Olympus AI panel (text chat, file upload, no voice)
    - voice: Full Olly voice experience (voice-first, Nova TTS, wake word, email)

    Access can be set per-user or per-group (job title pattern).
    User-level overrides group-level.
    """
    TIER_CHOICES = [
        ('none', 'No AI Access'),
        ('panel', 'Olympus AI Panel (text only)'),
        ('voice', 'Olly Voice (full experience)'),
    ]

    # Per-user assignment (takes priority)
    user = models.OneToOneField('auth.User', on_delete=models.CASCADE, null=True, blank=True, related_name='olly_access')

    # Group-based assignment (by job title pattern)
    job_title_pattern = models.CharField(max_length=255, blank=True, default='',
        help_text='Match employees by job title (case-insensitive contains). e.g. "VP", "Director", "Regional"')
    property_name_pattern = models.CharField(max_length=255, blank=True, default='',
        help_text='Match employees by property name. e.g. "Olympus Property Corp" for home office')

    tier = models.CharField(max_length=10, choices=TIER_CHOICES, default='none')
    granted_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."olly_access_tier"'
        ordering = ['-tier', 'job_title_pattern']

    def __str__(self):
        if self.user:
            return f"{self.user.get_full_name() or self.user.username} -> {self.tier}"
        return f"[{self.job_title_pattern or self.property_name_pattern}] -> {self.tier}"


class OllyBotConversation(models.Model):
    """Stores Bot Framework conversation references for proactive messaging.

    When a user installs or messages the Olly bot in Teams, we save
    the conversation reference so we can message them later without
    them initiating first.
    """
    user_aad_id = models.CharField(max_length=255, unique=True, help_text='Azure AD object ID of the user')
    user_name = models.CharField(max_length=255, blank=True, default='')
    conversation_id = models.CharField(max_length=500, blank=True, default='')
    conversation_ref = models.TextField(help_text='JSON-serialized ConversationReference from Bot Framework')
    chat_history = models.TextField(blank=True, default='', help_text='JSON array of recent chat messages for AI context')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."olly_bot_conversation"'

    def __str__(self):
        return f"BotConv: {self.user_name} ({self.user_aad_id[:8]}...)"


class OllyMonitorJob(models.Model):
    """A web page monitoring job managed by Olly via Teams.

    Olly periodically fetches the target URL and checks whether the
    user-specified condition is met (e.g. 'registration is complete').
    Status updates are posted to the user's Olly-AI Teams chat.
    """
    STATUS_CHOICES = [
        ('pending_url', 'Waiting for URL'),
        ('active', 'Actively Monitoring'),
        ('paused', 'Paused'),
        ('condition_met', 'Condition Met'),
        ('stopped', 'Stopped'),
    ]

    user = models.ForeignKey('auth.User', on_delete=models.CASCADE, related_name='olly_monitors')
    url = models.URLField(max_length=2000, blank=True, default='')
    condition = models.TextField(help_text='What to look for, e.g. "registration is complete"')
    interval_minutes = models.PositiveIntegerField(default=120, help_text='How often to check (minutes)')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending_url')
    teams_chat_id = models.CharField(max_length=500, blank=True, default='')
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_result = models.TextField(blank=True, default='', help_text='Summary of what was found on last check')
    check_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."olly_monitor_job"'
        ordering = ['-created_at']

    def __str__(self):
        return f"Monitor #{self.pk}: {self.condition[:50]} ({self.status})"


class EliseAIMetrics(models.Model):
    """EliseAI leasing metrics by property — imported from CSV export.
    Used to supplement Knock data for LivCor/Yardi properties in the Monday report.
    """
    property_name = models.CharField(max_length=255)
    report_start = models.DateField(null=True, blank=True)
    report_end = models.DateField(null=True, blank=True)
    interests = models.IntegerField(default=0)
    engaged_leads = models.IntegerField(default=0)
    leads = models.IntegerField(default=0)
    tours_booked = models.IntegerField(default=0)
    tours_attended = models.IntegerField(default=0)
    applications = models.IntegerField(default=0)
    leases_signed = models.IntegerField(default=0)
    follow_ups = models.IntegerField(default=0)
    lead_messages = models.IntegerField(default=0)
    lead_messages_email_sms = models.IntegerField(default=0)
    ai_messages = models.IntegerField(default=0)
    ai_tours_booked = models.IntegerField(default=0)
    ai_tours_attended = models.IntegerField(default=0)
    ai_leases_signed = models.IntegerField(default=0)
    cross_sell_leads = models.IntegerField(default=0)
    re_engaged_leads = models.IntegerField(default=0)
    hours_saved = models.FloatField(default=0)
    lead_engaged_rate = models.CharField(max_length=20, blank=True, default='')
    lead_booked_tour_rate = models.CharField(max_length=20, blank=True, default='')
    lead_attended_tour_rate = models.CharField(max_length=20, blank=True, default='')
    lead_signed_rate = models.CharField(max_length=20, blank=True, default='')
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."elise_ai_metrics"'
        ordering = ['property_name']
        indexes = [
            models.Index(fields=['property_name']),
            models.Index(fields=['report_end']),
        ]

    def __str__(self):
        return f"{self.property_name} ({self.report_end})"


class LoopTieHistory(models.Model):
    """History of residents who received Loop & Tie welcome gifts.
    Used to prevent duplicate gifts and track batch sends.
    """
    property_name = models.CharField(max_length=200)
    property_number = models.CharField(max_length=20, db_index=True)  # OneSiteID
    unit_number = models.CharField(max_length=20)
    resident_member_id = models.CharField(max_length=20)
    first_name = models.CharField(max_length=100)  # stored lowercase
    last_name = models.CharField(max_length=100)   # stored lowercase
    email = models.CharField(max_length=200, blank=True, default='')
    phone = models.CharField(max_length=30, blank=True, default='')
    move_in_date = models.DateField(null=True, blank=True)
    household_status = models.CharField(max_length=50, blank=True, default='')
    resident_since = models.DateField(null=True, blank=True)
    batch_date = models.DateField(null=True, blank=True, db_index=True)
    batch_id = models.CharField(max_length=50, blank=True, default='')
    source = models.CharField(max_length=20, default='realpage')  # realpage or yardi
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."loop_tie_history"'
        unique_together = ('property_number', 'resident_member_id', 'first_name', 'last_name', 'move_in_date')
        indexes = [
            models.Index(fields=['batch_date']),
            models.Index(fields=['move_in_date']),
        ]

    def __str__(self):
        return f"{self.first_name} {self.last_name} @ {self.property_name} ({self.move_in_date})"


class LoopTieEmailSettings(models.Model):
    """Singleton (pk=1) holding the editable Send-to-Vendor email template
    for the Move-In Gift Fulfillment page. Replaces hard-coded recipients +
    body. Edited via the compose modal's "Save as default" button.
    """
    vendor_email = models.CharField(max_length=200)
    cc_emails = models.TextField(blank=True, default='')
    subject_template = models.CharField(max_length=255)
    body_template_html = models.TextField()
    updated_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."loop_tie_email_settings"'

    def __str__(self):
        return f"LoopTieEmailSettings(to={self.vendor_email}, updated_at={self.updated_at})"


class SmsPhoneRegistry(models.Model):
    """Maps employee phone numbers to user accounts for SMS receipt uploads."""
    phone_digits = models.CharField(max_length=10, unique=True, db_index=True,
                                    help_text='Last 10 digits of phone number')
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE, related_name='sms_phones')
    display_name = models.CharField(max_length=255, blank=True, default='')
    verified = models.BooleanField(default=False)
    verification_code = models.CharField(max_length=6, blank=True, default='')
    registered_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."sms_phone_registry"'

    def __str__(self):
        return f"{self.phone_digits} → {self.user.email}"


class ForecastHistory(models.Model):
    """Stores daily forecast snapshots for accuracy tracking.

    Replaces the old _forecast_history.json file approach.
    Each row = one (date, month-label) prediction.
    """
    forecast_date = models.DateField(db_index=True)
    label = models.CharField(max_length=10)          # e.g. 'May-26'
    occupancy = models.DecimalField(max_digits=5, decimal_places=1)
    revenue = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        db_table = '"web_ai"."forecast_history"'
        unique_together = (('forecast_date', 'label'),)


class AzureGroupCache(models.Model):
    """DB-level cache for Azure AD group UUID → display name mappings.

    Survives server restarts (unlike LocMemCache) so the first login after
    a deploy does not need to call Microsoft Graph for every group.
    """
    group_uuid = models.CharField(max_length=36, unique=True, db_index=True)
    display_name = models.CharField(max_length=256)
    last_resolved = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."azure_group_cache"'

    def __str__(self):
        return f"{self.group_uuid} -> {self.display_name}"


class ConcessionByUnit(models.Model):
    """Per-unit concession data from OneSite Rents Concessions reports.

    Change-tracking: lookup by (pms_id, bldg_unit, is_current=True).
    If lease_start_date shifts >14 days AND move_in_date is not NULL,
    old record is marked is_current=False and a new record is inserted.
    Otherwise the existing record is updated in place.

    Connects to other unit-level models via site_id_property_unit_number
    which equals '{pms_id}_{bldg_unit}'.
    """
    pms_id = models.CharField(max_length=20, db_index=True)
    property_name = models.CharField(max_length=200)
    bldg_unit = models.CharField(max_length=30)
    site_id_property_unit_number = models.CharField(max_length=60, db_index=True,
        help_text='Computed: {pms_id}_{bldg_unit} — join key to other unit tables')
    floorplan = models.CharField(max_length=30, blank=True, default='')
    resident_name = models.CharField(max_length=200, blank=True, default='')
    move_in_date = models.DateField(null=True, blank=True)
    lease_start_date = models.DateField(null=True, blank=True)
    total_conc_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    total_conc_remaining = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    conc_end_date = models.DateField(null=True, blank=True)
    conc_end_date_extended = models.BooleanField(default=False,
        help_text='True if billing end date is past lease end (asterisk in report)')
    lease_term = models.IntegerField(null=True, blank=True)
    market_rent = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    lease_rent = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    current_month_conc = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    report_date = models.DateField(help_text='Date from the report header')
    is_current = models.BooleanField(default=True, db_index=True,
        help_text='False = superseded by a newer record for this unit')
    insert_date = models.DateTimeField(auto_now_add=True)
    last_update_date = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."concession_by_unit"'
        indexes = [
            models.Index(fields=['pms_id', 'bldg_unit', 'is_current']),
            models.Index(fields=['site_id_property_unit_number', 'is_current']),
            models.Index(fields=['lease_start_date']),
            models.Index(fields=['report_date']),
        ]

    def save(self, *args, **kwargs):
        self.site_id_property_unit_number = f"{self.pms_id}_{self.bldg_unit}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.pms_id} {self.bldg_unit} — {self.resident_name}"


class ConcessionProjectionByUnit(models.Model):
    """Monthly concession projections per unit from OneSite Rents reports.

    Stores one row per unit per projection month (normalized).
    Upserted on each import by (pms_id, bldg_unit, projection_year, projection_month).
    """
    pms_id = models.CharField(max_length=20, db_index=True)
    property_name = models.CharField(max_length=200)
    bldg_unit = models.CharField(max_length=30)
    site_id_property_unit_number = models.CharField(max_length=60, db_index=True)
    floorplan = models.CharField(max_length=30, blank=True, default='')
    resident_name = models.CharField(max_length=200, blank=True, default='')
    projection_year = models.SmallIntegerField()
    projection_month = models.SmallIntegerField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    is_future = models.BooleanField(default=False,
        help_text='True for the "Future" bucket (beyond 12-month window)')
    report_date = models.DateField()
    insert_date = models.DateTimeField(auto_now_add=True)
    last_update_date = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."concession_projection_by_unit"'
        unique_together = ('pms_id', 'bldg_unit', 'projection_year', 'projection_month', 'is_future')
        indexes = [
            models.Index(fields=['pms_id', 'bldg_unit']),
            models.Index(fields=['report_date']),
        ]

    def save(self, *args, **kwargs):
        self.site_id_property_unit_number = f"{self.pms_id}_{self.bldg_unit}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.pms_id} {self.bldg_unit} — {self.projection_year}-{self.projection_month:02d}"


class ManagementFeeCollected(models.Model):
    """
    Monthly management fee / collections data per property.

    Stores daily snapshots from the OneSite Management Fee Summary report.
    Used to calculate Delinquency % of Collections on the overview page.
    The fiscal_period flip on the report signals month-end close — the last
    row for a given fiscal_period is the final end-of-month number.

    Identifiers:
      - property_code: Olympus internal code (join key, RLS key, unique key)
      - onesite_id:    OneSite PMS ID (source traceability only)

    DDL lives in the database (SET ROLE pattern); this model is unmanaged.
    """
    property_code = models.IntegerField(db_index=True)
    onesite_id = models.CharField(max_length=20, db_index=True)
    property_name = models.CharField(max_length=255)
    fiscal_period = models.CharField(max_length=6)  # MMYYYY, zero-padded
    report_date = models.DateField()
    collected_amount = models.DecimalField(max_digits=14, decimal_places=2,
                                           null=True, blank=True)
    gross_fee_amount = models.DecimalField(max_digits=14, decimal_places=2,
                                           null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = '"web_ai"."management_fee_collected"'

    def __str__(self):
        return f"{self.property_name} {self.fiscal_period} ({self.report_date})"


class OllyReminder(models.Model):
    """Deferred Teams DM from Olly. A scheduled management command sweeps
    rows whose send_at has passed and dispatches via send_proactive_message().
    """
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('failed', 'Failed'),
        ('canceled', 'Canceled'),
    ]

    user_email = models.CharField(max_length=320)
    send_at = models.DateTimeField()
    subject = models.CharField(max_length=500, blank=True, null=True)
    html_body = models.TextField()
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='pending')
    sent_at = models.DateTimeField(blank=True, null=True)
    error = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.CharField(max_length=320, blank=True, null=True)

    class Meta:
        managed = False
        db_table = '"web_ai"."olly_reminder"'
        ordering = ['send_at']

    def __str__(self):
        return f"Reminder #{self.pk} -> {self.user_email} @ {self.send_at} ({self.status})"


class TrendChartCache(models.Model):
    """Per-(metric, month_end, RLS context) cache backing /api/kpi-trends/
    and /api/overview-trends/. Populated on endpoint cache-miss and by the
    refresh_trend_cache management command. See Approved/slow-trend-charts/."""
    metric = models.CharField(max_length=40, db_index=True)
    month_end = models.DateField(db_index=True)
    rls_hash = models.CharField(max_length=64, db_index=True)
    state_filter = models.CharField(max_length=2, blank=True, default="")
    as_of_mode = models.CharField(max_length=40, default="current")

    property_numbers = models.JSONField(default=list)
    property_names = models.JSONField(default=list)

    value = models.JSONField()

    built_ts = models.DateTimeField(auto_now_add=True)
    refreshed_ts = models.DateTimeField(auto_now=True)
    is_final = models.BooleanField(default=False)

    class Meta:
        db_table = '"web_ai"."trend_chart_cache"'
        unique_together = [("metric", "month_end", "rls_hash", "state_filter", "as_of_mode")]
        indexes = [
            models.Index(
                fields=["metric", "rls_hash", "state_filter", "as_of_mode", "month_end"],
                name="tcc_lookup_idx",
            ),
            models.Index(
                fields=["metric", "month_end"],
                name="tcc_metric_month_idx",
            ),
        ]

    def __str__(self):
        return f"{self.metric}@{self.month_end} rls={self.rls_hash}"


class OpsPropertyAudit(models.Model):
    """Monthly OPS property audit metrics imported from Z:/Charlotte/OPS/*.xlsm.
    
    One row per property per month. Managed=True so Django creates/owns the table.
    """
    property_name               = models.CharField(max_length=200)
    period                      = models.DateField(help_text="First day of the month this row covers")
    online_invoice_pct          = models.FloatField(null=True, blank=True, help_text="Goal ≥ 90%")
    paper_invoice_pct           = models.FloatField(null=True, blank=True, help_text="Goal ≤ 10%")
    rog_approval_cycle_time_avg = models.FloatField(null=True, blank=True, help_text="Goal ≤ 2 days")
    invoices_on_order_count     = models.IntegerField(null=True, blank=True)
    orders_after_invoice_count  = models.IntegerField(null=True, blank=True)
    orders_after_invoice_pct    = models.FloatField(null=True, blank=True, help_text="Goal ≤ 5%")
    orders_older_30_days        = models.IntegerField(null=True, blank=True, help_text="Goal = 0")
    imported_at                 = models.DateTimeField(auto_now=True)

    class Meta:
        db_table        = 'ops_property_audit'
        unique_together = ('property_name', 'period')
        ordering        = ['property_name', 'period']

    def __str__(self):
        return f"{self.property_name} – {self.period.strftime('%Y-%m')}"


class RentalIncomePivot(models.Model):
    """Market-level pivot data from the PIVOTS tab of the Monthly Rental Income Review."""
    period  = models.DateField(help_text="First day of the report month")
    market  = models.CharField(max_length=100)

    gross_income_actual     = models.FloatField(null=True, blank=True)
    gross_income_budget     = models.FloatField(null=True, blank=True)
    gross_income_delta      = models.FloatField(null=True, blank=True)
    gross_income_pct_delta  = models.FloatField(null=True, blank=True)

    vacancy_actual          = models.FloatField(null=True, blank=True)
    vacancy_budget          = models.FloatField(null=True, blank=True)
    vacancy_delta           = models.FloatField(null=True, blank=True)
    vacancy_pct_delta       = models.FloatField(null=True, blank=True)

    concession_actual       = models.FloatField(null=True, blank=True)
    concession_budget       = models.FloatField(null=True, blank=True)
    concession_delta        = models.FloatField(null=True, blank=True)
    concession_pct_delta    = models.FloatField(null=True, blank=True)

    total_rental_actual     = models.FloatField(null=True, blank=True)
    total_rental_budget     = models.FloatField(null=True, blank=True)
    total_rental_delta      = models.FloatField(null=True, blank=True)
    total_rental_pct_delta  = models.FloatField(null=True, blank=True)

    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table        = 'rental_income_pivot'
        unique_together = ('period', 'market')
        ordering        = ['period', 'market']

    def __str__(self):
        return f"{self.market} – {self.period.strftime('%Y-%m')}"


class RentalIncomeProperty(models.Model):
    """Property-level data from the Rental Income tab of the Monthly Rental Income Review."""
    period      = models.DateField(help_text="First day of the report month")
    asset_name  = models.CharField(max_length=255)
    market      = models.CharField(max_length=100, blank=True)

    gross_income_actual     = models.FloatField(null=True, blank=True)
    gross_income_budget     = models.FloatField(null=True, blank=True)
    gross_income_delta      = models.FloatField(null=True, blank=True)
    gross_income_pct_delta  = models.FloatField(null=True, blank=True)

    concession_actual       = models.FloatField(null=True, blank=True)
    concession_budget       = models.FloatField(null=True, blank=True)
    concession_delta        = models.FloatField(null=True, blank=True)
    concession_pct_delta    = models.FloatField(null=True, blank=True)

    vacancy_actual          = models.FloatField(null=True, blank=True)
    vacancy_budget          = models.FloatField(null=True, blank=True)
    vacancy_delta           = models.FloatField(null=True, blank=True)
    vacancy_pct_delta       = models.FloatField(null=True, blank=True)

    last_mo_rental          = models.FloatField(null=True, blank=True)

    total_rental_actual     = models.FloatField(null=True, blank=True)
    total_rental_budget     = models.FloatField(null=True, blank=True)
    total_rental_delta      = models.FloatField(null=True, blank=True)
    total_rental_pct_delta  = models.FloatField(null=True, blank=True)
    total_rental_delta_12   = models.FloatField(null=True, blank=True, help_text="Annualised delta")

    tradeout_new_leases     = models.FloatField(null=True, blank=True)
    tradeout_renewals       = models.FloatField(null=True, blank=True)
    tradeout_combined       = models.FloatField(null=True, blank=True)

    economic_occupancy      = models.FloatField(null=True, blank=True)
    department              = models.CharField(max_length=100, blank=True)
    status                  = models.CharField(max_length=20, blank=True, help_text="Red/Yellow/Green")

    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table        = 'rental_income_property'
        unique_together = ('period', 'asset_name')
        ordering        = ['period', 'market', 'asset_name']

    def __str__(self):
        return f"{self.asset_name} – {self.period.strftime('%Y-%m')}"


class PrivateRentalIncomeProperty(models.Model):
    """Property-level data for the Private Portfolio Monthly Rental Income Review.
    Sourced from Z:/BI_Reports/Financial Data/ Budget Report (budget) and
    Income Statement Trend (actuals)."""
    period      = models.DateField(help_text="First day of the report month")
    asset_name  = models.CharField(max_length=255)
    property_number = models.IntegerField(null=True, blank=True)

    gross_income_actual     = models.FloatField(null=True, blank=True)
    gross_income_budget     = models.FloatField(null=True, blank=True)
    gross_income_delta      = models.FloatField(null=True, blank=True)
    gross_income_pct_delta  = models.FloatField(null=True, blank=True)

    concession_actual       = models.FloatField(null=True, blank=True)
    concession_budget       = models.FloatField(null=True, blank=True)
    concession_delta        = models.FloatField(null=True, blank=True)
    concession_pct_delta    = models.FloatField(null=True, blank=True)

    vacancy_actual          = models.FloatField(null=True, blank=True)
    vacancy_budget          = models.FloatField(null=True, blank=True)
    vacancy_delta           = models.FloatField(null=True, blank=True)
    vacancy_pct_delta       = models.FloatField(null=True, blank=True)

    total_rental_actual     = models.FloatField(null=True, blank=True)
    total_rental_budget     = models.FloatField(null=True, blank=True)
    total_rental_delta      = models.FloatField(null=True, blank=True)
    total_rental_pct_delta  = models.FloatField(null=True, blank=True)

    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table        = 'private_rental_income_property'
        unique_together = ('period', 'asset_name')
        ordering        = ['period', 'asset_name']

    def __str__(self):
        return f"{self.asset_name} – {self.period.strftime('%Y-%m')}"


class PropertyMarketSubmarket(models.Model):
    """Per-property Market / Submarket classification.

    Seeded from Comp Averages.xlsx 'Unique' tab as an interim source until
    the RealPage Market Analytics scraper lands. Once the scraper is wired
    up it will write to this same table — consumers don't need to change.
    """
    asset_name  = models.CharField(max_length=128, primary_key=True)
    market      = models.CharField(max_length=200, blank=True, null=True)
    submarket   = models.CharField(max_length=200, blank=True, null=True)
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'property_market_submarket'
        ordering = ['asset_name']

    def __str__(self):
        return f"{self.asset_name}: {self.market} / {self.submarket}"


class ImpersonationLog(models.Model):
    """Audit row for every developer/help-desk impersonation start+stop event.

    See ``dashboard/impersonation.py`` for the middleware + view code that
    writes these rows. PROTECT on FKs guarantees the audit history can never
    be silently lost via cascade.
    """
    impersonator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='impersonations_initiated',
        on_delete=models.PROTECT,
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='impersonations_received',
        on_delete=models.PROTECT,
    )
    started_ts = models.DateTimeField(auto_now_add=True)
    stopped_ts = models.DateTimeField(null=True, blank=True)
    stop_reason = models.CharField(max_length=64, blank=True, default='')
    impersonator_ip = models.CharField(max_length=64, blank=True, default='')
    reason = models.CharField(max_length=500, blank=True, default='')

    class Meta:
        db_table = '"web_ai"."impersonation_log"'
        indexes = [
            models.Index(fields=['impersonator', 'started_ts']),
            models.Index(fields=['target', 'started_ts']),
        ]
        ordering = ['-started_ts']

    def __str__(self):
        return f'#{self.pk} {self.impersonator_id} -> {self.target_id} @ {self.started_ts}'


class PortfolioDigestSubscriber(models.Model):
    """Self-service subscriber list for the daily Portfolio Overview email.
    Managed via /portfolio-digest/subscribers/. Soft-delete (is_active=False)
    preserves the audit trail; never hard-delete rows."""
    email = models.EmailField(unique=True, db_index=True)
    added_by = models.CharField(max_length=254, blank=True)
    added_ts = models.DateTimeField(auto_now_add=True)
    removed_ts = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = '"web_ai"."portfolio_digest_subscriber"'
        ordering = ['email']

    def __str__(self):
        return self.email


class CardSpendDigestSubscriber(models.Model):
    """Self-service subscriber list for the weekly Corporate Card Spend email.
    Managed via /card-spend/subscribers/. Soft-delete (is_active=False)
    preserves the audit trail; never hard-delete rows."""
    email = models.EmailField(unique=True, db_index=True)
    added_by = models.CharField(max_length=254, blank=True)
    added_ts = models.DateTimeField(auto_now_add=True)
    removed_ts = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = '"web_ai"."card_spend_digest_subscriber"'
        ordering = ['email']

    def __str__(self):
        return self.email


class PropertyDigestSubscriber(models.Model):
    """Self-service subscriber for the daily Property Digest email.

    Unlike PortfolioDigestSubscriber (whole-portfolio), each subscriber here
    picks specific communities via the related PropertyDigestSubscription rows.
    Managed via /property-digest/manage/<token>/. Soft-delete (is_active=False)
    preserves the audit trail; never hard-delete rows."""
    CADENCE_CHOICES = [('daily', 'Daily'), ('weekly', 'Weekly')]

    email = models.EmailField(unique=True, db_index=True)
    cadence = models.CharField(max_length=10, choices=CADENCE_CHOICES, default='daily')
    added_by = models.CharField(max_length=254, blank=True)
    added_ts = models.DateTimeField(auto_now_add=True)
    removed_ts = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = '"web_ai"."property_digest_subscriber"'
        ordering = ['email']

    def __str__(self):
        return self.email


class PropertyDigestSubscription(models.Model):
    """One community a PropertyDigestSubscriber wants updates for.

    property_name is cached at subscribe-time for display/labeling; the canonical
    join key is property_number. Access is re-checked against the subscriber's
    RLS scope at send-time, so a stored row never leaks data if access is revoked.
    """
    subscriber = models.ForeignKey(
        PropertyDigestSubscriber, on_delete=models.CASCADE, related_name='subscriptions'
    )
    property_number = models.IntegerField(db_index=True)
    property_name = models.CharField(max_length=255, blank=True)
    added_ts = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."property_digest_subscription"'
        unique_together = [('subscriber', 'property_number')]
        ordering = ['property_name']

    def __str__(self):
        return f'{self.subscriber.email} → {self.property_name or self.property_number}'


# ── Daily Focus Meeting ───────────────────────────────────────────────────────

class DailyFocusMeeting(models.Model):
    """Tracks a single occurrence of the recurring Daily Focus Meeting.

    Created once per calendar day by the dispatch runner.  ``original_body_html``
    is populated exactly once (at create-time from the Graph calendarView body)
    and never overwritten, so ``compile_agenda`` can regenerate idempotently
    without accumulating prior-agenda content.
    """
    event_id = models.CharField(max_length=512, unique=True, db_index=True)
    organizer_email = models.CharField(max_length=255)
    meeting_date = models.DateField(db_index=True)
    start_dt = models.DateTimeField()
    end_dt = models.DateTimeField()
    subject = models.CharField(max_length=255)
    is_cancelled = models.BooleanField(default=False)
    original_body_html = models.TextField(blank=True, default='')
    intake_sent_at = models.DateTimeField(null=True, blank=True)
    agenda_compiled_at = models.DateTimeField(null=True, blank=True)
    agenda_html = models.TextField(blank=True, default='')
    agenda_patched_at = models.DateTimeField(null=True, blank=True)
    # Stamped when the compiled agenda is emailed to attendees (~15 min before
    # the meeting). Replaces the old per-edit Outlook body PATCH, which
    # re-notified every attendee each time someone added an item.
    agenda_emailed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default='')
    # Phase 3: when a meeting is cancelled, _carry_over_from_cancelled() walks
    # this meeting's saved submission entries into the NEXT non-cancelled
    # meeting's submissions, then stamps carried_over_at here so we never
    # re-carry the same source twice.
    carried_over_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."daily_focus_meeting"'
        indexes = [
            models.Index(fields=['meeting_date'], name='daily_focus_meeting_08060b_idx'),
            models.Index(fields=['organizer_email', 'meeting_date'], name='daily_focus_organiz_9f9d7d_idx'),
        ]

    def __str__(self):
        return f'DailyFocusMeeting {self.meeting_date} ({self.event_id[:16]}…)'


class DailyFocusSubmission(models.Model):
    """One attendee's intake response for a single meeting occurrence.

    ``responses`` schema (v2): ``dict[topic_key, list[entry_dict]]``. Each entry has
    its own ``entry_id`` (uuid hex). ``__priority__`` and other reserved keys at the
    top level are not topic keys and are ignored by the bucketizer.

    ``submitted_at`` = manual Save-now click.
    ``auto_submitted_at`` = finalize cron stamp at ``start_dt - 5min``.
    The compile job includes any submission with either timestamp set.
    """
    ROLE_CHOICES = [
        ('organizer', 'organizer'),
        ('required', 'required'),
        ('optional', 'optional'),
    ]
    meeting = models.ForeignKey(
        DailyFocusMeeting,
        on_delete=models.CASCADE,
        related_name='submissions',
    )
    attendee_email = models.CharField(max_length=255)
    attendee_name = models.CharField(max_length=255, blank=True)
    attendee_role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    token = models.CharField(max_length=64, unique=True, db_index=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    auto_submitted_at = models.DateTimeField(null=True, blank=True)
    version = models.IntegerField(default=0)
    email_opened_at = models.DateTimeField(null=True, blank=True)
    selected_topics = models.JSONField(default=list)
    responses = models.JSONField(default=dict)
    priority_level = models.CharField(max_length=20, blank=True)
    additional_notes = models.TextField(blank=True, default='')
    # When the bound meeting is cancelled in Outlook, the rebind helper points
    # this row at its successor (notes copied across; this row is read-only).
    migrated_to = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='migrated_from',
    )
    migrated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."daily_focus_submission"'
        unique_together = [('meeting', 'attendee_email')]

    def __str__(self):
        return f'DailyFocusSubmission {self.attendee_email} @ {self.meeting.meeting_date}'


class DailyFocusAttachment(models.Model):
    """Image upload attached to a single entry inside a submission's responses.

    ``entry_id`` matches the ``entry_id`` inside ``submission.responses[topic_key]``.
    """
    submission = models.ForeignKey(
        DailyFocusSubmission,
        on_delete=models.CASCADE,
        related_name='attachments',
    )
    entry_id = models.CharField(max_length=32, db_index=True)
    topic_key = models.CharField(max_length=32)
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=64)
    size_bytes = models.IntegerField()
    storage_path = models.CharField(max_length=512)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"web_ai"."daily_focus_attachment"'

    def __str__(self):
        return f'DailyFocusAttachment {self.filename} (sub={self.submission_id} entry={self.entry_id})'
