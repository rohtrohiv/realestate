-- ==========================================================================
-- web_ai.vw_property_timeline  (regenerated from LIVE DB 2026-06-29)
-- ==========================================================================
-- FULL-HISTORY view: all tenures preserved (no DISTINCT ON). Companion to
-- vw_property_source_of_truth. Historical rows use the stage equity_partner.
-- management_end_date (2026-06-29): DB-maintained; see set_management_end_date.
-- Authoritative live definition -- regenerate via pg_get_viewdef, don't hand-edit.
-- ==========================================================================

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
