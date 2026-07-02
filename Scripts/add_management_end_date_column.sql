-- ==========================================================================
-- Add management_end_date to the property stage table   (2026-06-29)
-- ==========================================================================
--
-- management_end_date marks the date Olympus STOPPED managing a property.
-- It is distinct from disposition_date (the sale date): a property can be
-- third-party managed and never sold by us, or owned past the end of a
-- management engagement.
--
-- DB-MAINTAINED column:
--   - Populated directly in the DB via the `set_management_end_date`
--     management command (or SQL), NOT from the portfolio Excel.
--   - Intentionally EXCLUDED from Scripts/import_portfolio_excel.py's
--     COLUMN_MAP so nightly Excel re-imports never read, set, or clear it.
--     (The loader only ever writes columns it knows about, and never deletes
--      rows, so a value set here survives every re-import.)
--
-- Record-only as of 2026-06-29: this column does NOT yet gate the active
-- property set (dashboard.property_utils.get_active_properties_for_period is
-- unchanged). It is surfaced for reporting/export only.
-- ==========================================================================

ALTER TABLE analytics.dim_real_estate_owned_managed_property_stage
    ADD COLUMN IF NOT EXISTS management_end_date date;

COMMENT ON COLUMN analytics.dim_real_estate_owned_managed_property_stage.management_end_date
    IS 'Date Olympus stopped managing the property. Independent of disposition_date (sale). DB-maintained (not from the portfolio Excel). Record-only as of 2026-06-29 (does not gate the active-property set).';
