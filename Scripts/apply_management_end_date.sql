-- ==========================================================================
-- APPLY management_end_date  (rebuilt from LIVE view definitions 2026-06-29)
-- Run the WHOLE file as ONE transaction (Execute SQL Script). Adds the column,
-- re-creates both views (column appended at END), verifies row counts are
-- unchanged (198/225) and the new column is all-NULL, and ABORTS
-- (rolls back everything) if anything is off.
-- ==========================================================================
BEGIN;

ALTER TABLE analytics.dim_real_estate_owned_managed_property_stage
    ADD COLUMN IF NOT EXISTS management_end_date date;

COMMENT ON COLUMN analytics.dim_real_estate_owned_managed_property_stage.management_end_date
    IS 'Date Olympus stopped managing the property. Independent of disposition_date (sale). DB-maintained (not from the portfolio Excel). Record-only as of 2026-06-29 (does not gate the active-property set).';

CREATE OR REPLACE VIEW web_ai.vw_property_source_of_truth AS
 SELECT reop.property_id AS property_code,
        CASE
            WHEN ip.property_name IS NULL THEN reop.property_name
            ELSE ip.property_name
        END AS community_name,
    reop.year_built::integer AS year_built,
    reop.acquisition_date,
    reop.disposition_date AS original_sold_date,
    ip.onsiteid AS pms_id,
    reop.city,
    reop.state,
    ip.zip_code,
    ip.fax,
    ip.phone,
    ip.business_manager,
    ip.bm_email_address,
    ip.asst_manager,
    ip.lead_maintenance,
    ip.regional_director,
    ip.regional_vp_sr_vp,
    ip.street_address,
    ip.regional_area_manager,
        CASE
            WHEN ip.investor IS NULL THEN reop.equity_partner
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%BLACKSTONE/LIVCOR%'::text THEN 'Livcor'::character varying
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%3RD PARTY MANAGER%'::text THEN '3rd Party Manager'::character varying
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%LIVCOR%'::text THEN 'Livcor'::character varying
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%ARTEMIS%'::text THEN 'Artemis'::character varying
            WHEN ip.onsiteid IS NOT NULL THEN ip.investor
            ELSE NULL::character varying
        END AS equity_partner,
    reop.unit_count,
    reop.recap,
    reop.is_current_flag,
    reop.management_date,
    reop.purchase_price,
    reop.price_per_unit,
    reop.going_in_cap_rate,
    reop.type,
    reop.seller,
    reop.seller_contact,
    reop.lender,
    reop.ltv,
    reop.initial_loan_balance,
    reop.current_total_loan_balance,
    reop.estimated_value,
    reop.est_per_unit,
    reop.cost_basis,
    reop.cost_basis_per_unit,
    reop.net_equity,
    reop.recap_price,
    reop.sale_price,
    reop.sale_price_per_unit,
    reop.em,
    reop.irr,
    ROW(reop.property_id, reop.property_name, reop.city, reop.state, reop.year_built, reop.unit_count, reop.acquisition_date, reop.management_date, reop.purchase_price, reop.price_per_unit, reop.going_in_cap_rate, reop.type, reop.seller, reop.seller_contact, reop.equity_partner, reop.lender, reop.ltv, reop.initial_loan_balance, reop.current_total_loan_balance, reop.estimated_value, reop.est_per_unit, reop.cost_basis, reop.cost_basis_per_unit, reop.net_equity, reop.recap, reop.recap_price, reop.disposition_date, reop.sale_price, reop.sale_price_per_unit, reop.em, reop.irr, reop.js_name, reop.is_current_flag, reop.updated_at, reop.insert_at, reop.management_end_date)::analytics.dim_real_estate_owned_managed_property_stage AS reop,
    reop.js_name,
    COALESCE(m.property_mapped_id, reop.property_id) AS pms_property_code,
    COALESCE(rmpi."Regional VP", ip.regional_vp_sr_vp)::character varying(100) AS "Regional VP",
    COALESCE(rmpi."Senior VP", ip.senior_vp)::character varying(100) AS "Senior VP",
    reop.management_end_date
   FROM ( SELECT DISTINCT ON (dim_real_estate_owned_managed_property_stage.property_id) dim_real_estate_owned_managed_property_stage.property_id,
            dim_real_estate_owned_managed_property_stage.property_name,
            dim_real_estate_owned_managed_property_stage.city,
            dim_real_estate_owned_managed_property_stage.state,
            dim_real_estate_owned_managed_property_stage.year_built,
            dim_real_estate_owned_managed_property_stage.unit_count,
            dim_real_estate_owned_managed_property_stage.acquisition_date,
            dim_real_estate_owned_managed_property_stage.management_date,
            dim_real_estate_owned_managed_property_stage.purchase_price,
            dim_real_estate_owned_managed_property_stage.price_per_unit,
            dim_real_estate_owned_managed_property_stage.going_in_cap_rate,
            dim_real_estate_owned_managed_property_stage.type,
            dim_real_estate_owned_managed_property_stage.seller,
            dim_real_estate_owned_managed_property_stage.seller_contact,
            dim_real_estate_owned_managed_property_stage.equity_partner,
            dim_real_estate_owned_managed_property_stage.lender,
            dim_real_estate_owned_managed_property_stage.ltv,
            dim_real_estate_owned_managed_property_stage.initial_loan_balance,
            dim_real_estate_owned_managed_property_stage.current_total_loan_balance,
            dim_real_estate_owned_managed_property_stage.estimated_value,
            dim_real_estate_owned_managed_property_stage.est_per_unit,
            dim_real_estate_owned_managed_property_stage.cost_basis,
            dim_real_estate_owned_managed_property_stage.cost_basis_per_unit,
            dim_real_estate_owned_managed_property_stage.net_equity,
            dim_real_estate_owned_managed_property_stage.recap,
            dim_real_estate_owned_managed_property_stage.recap_price,
            dim_real_estate_owned_managed_property_stage.disposition_date,
            dim_real_estate_owned_managed_property_stage.sale_price,
            dim_real_estate_owned_managed_property_stage.sale_price_per_unit,
            dim_real_estate_owned_managed_property_stage.em,
            dim_real_estate_owned_managed_property_stage.irr,
            dim_real_estate_owned_managed_property_stage.js_name,
            dim_real_estate_owned_managed_property_stage.is_current_flag,
            dim_real_estate_owned_managed_property_stage.updated_at,
            dim_real_estate_owned_managed_property_stage.insert_at,
            dim_real_estate_owned_managed_property_stage.management_end_date
           FROM analytics.dim_real_estate_owned_managed_property_stage
          ORDER BY dim_real_estate_owned_managed_property_stage.property_id, dim_real_estate_owned_managed_property_stage.disposition_date NULLS FIRST, dim_real_estate_owned_managed_property_stage.insert_at DESC NULLS LAST) reop
     LEFT JOIN analytics.dim_map_recap_finincials_property m ON m.property_id = reop.property_id AND m.property_id <> m.property_mapped_id
     LEFT JOIN analytics.vw_bi_dim_info_property ip ON ip.entity_id = COALESCE(m.property_mapped_id, reop.property_id)
     LEFT JOIN analytics.revenue_management_property_info rmpi ON rmpi."Property #" = reop.property_id
  WHERE reop.is_current_flag::text = 'Y'::text;

CREATE OR REPLACE VIEW web_ai.vw_property_timeline AS
 SELECT reop.property_id AS property_code,
        CASE
            WHEN ip.property_name IS NULL THEN reop.property_name
            ELSE ip.property_name
        END AS community_name,
    reop.year_built::integer AS year_built,
    reop.acquisition_date,
    reop.disposition_date AS original_sold_date,
    ip.onsiteid AS pms_id,
    reop.city,
    reop.state,
    ip.zip_code,
    ip.fax,
    ip.phone,
    ip.business_manager,
    ip.bm_email_address,
    ip.asst_manager,
    ip.lead_maintenance,
    ip.regional_director,
    ip.regional_vp_sr_vp,
    ip.street_address,
    ip.regional_area_manager,
        CASE
            WHEN reop.disposition_date IS NOT NULL THEN reop.equity_partner
            WHEN ip.investor IS NULL THEN reop.equity_partner
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%BLACKSTONE/LIVCOR%'::text THEN 'Livcor'::character varying
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%3RD PARTY MANAGER%'::text THEN '3rd Party Manager'::character varying
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%LIVCOR%'::text THEN 'Livcor'::character varying
            WHEN ip.onsiteid IS NOT NULL AND ip.investor::text ~~* '%ARTEMIS%'::text THEN 'Artemis'::character varying
            WHEN ip.onsiteid IS NOT NULL THEN ip.investor
            ELSE NULL::character varying
        END AS equity_partner,
    reop.unit_count,
    reop.recap,
    reop.is_current_flag,
    reop.management_date,
    reop.purchase_price,
    reop.price_per_unit,
    reop.going_in_cap_rate,
    reop.type,
    reop.seller,
    reop.seller_contact,
    reop.lender,
    reop.ltv,
    reop.initial_loan_balance,
    reop.current_total_loan_balance,
    reop.estimated_value,
    reop.est_per_unit,
    reop.cost_basis,
    reop.cost_basis_per_unit,
    reop.net_equity,
    reop.recap_price,
    reop.sale_price,
    reop.sale_price_per_unit,
    reop.em,
    reop.irr,
    reop.js_name,
    COALESCE(m.property_mapped_id, reop.property_id) AS pms_property_code,
    reop.management_end_date
   FROM analytics.dim_real_estate_owned_managed_property_stage reop
     LEFT JOIN analytics.dim_map_recap_finincials_property m ON m.property_id = reop.property_id AND m.property_id <> m.property_mapped_id
     LEFT JOIN analytics.vw_bi_dim_info_property ip ON ip.entity_id = COALESCE(m.property_mapped_id, reop.property_id);

DO $$
DECLARE now_sot int; now_tl int; nn_sot int; nn_tl int;
BEGIN
    SELECT count(*) INTO now_sot FROM web_ai.vw_property_source_of_truth;
    SELECT count(*) INTO now_tl  FROM web_ai.vw_property_timeline;
    SELECT count(*) INTO nn_sot  FROM web_ai.vw_property_source_of_truth WHERE management_end_date IS NOT NULL;
    SELECT count(*) INTO nn_tl   FROM web_ai.vw_property_timeline        WHERE management_end_date IS NOT NULL;
    IF now_sot <> 198 THEN RAISE EXCEPTION 'SOT row count is % (expected 198) -- ABORTING', now_sot; END IF;
    IF now_tl  <> 225  THEN RAISE EXCEPTION 'Timeline row count is % (expected 225) -- ABORTING', now_tl; END IF;
    IF nn_sot <> 0 THEN RAISE EXCEPTION 'SOT management_end_date has % non-NULL -- ABORTING', nn_sot; END IF;
    IF nn_tl  <> 0 THEN RAISE EXCEPTION 'Timeline management_end_date has % non-NULL -- ABORTING', nn_tl; END IF;
    RAISE NOTICE 'VERIFIED: management_end_date added (all NULL). Rows intact -- SOT=%, timeline=%.', now_sot, now_tl;
END $$;

COMMIT;
