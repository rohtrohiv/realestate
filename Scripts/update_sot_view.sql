-- ==========================================================================
-- Property Views Architecture (updated 2026-04-17)
-- ==========================================================================
--
-- Two views serve property data from the same source table:
--
--   vw_property_source_of_truth (this file)
--     - CURRENT-STATE ONLY — one row per property_id (213 rows)
--     - Uses DISTINCT ON to pick the active tenure (disposition NULL first)
--     - Safe for: dropdowns, property lists, current-period financial JOINs,
--       is_current_flag filtering, anything that only needs "what's active now"
--     - NOT safe for: as-of-date queries, historical analysis
--     - Used by: 50+ direct SQL queries across views.py, olly_db.py, etc.
--
--   vw_property_timeline
--     - FULL HISTORY — all tenures preserved (221 rows)
--     - No DISTINCT ON — re-acquisitions and transitions both visible
--     - Safe for: as-of-date logic ("was property X active on date Y?")
--     - Date gating in property_utils guarantees 0 or 1 row per property per date
--     - Used by: dashboard.property_utils (the only date-aware resolver)
--
-- Both read from: analytics.dim_real_estate_owned_managed_property_stage
-- Both enrich via: analytics.dim_map_recap_finincials_property (recap mapping)
--                  analytics.vw_bi_dim_info_property (PMS/RealPage data)
--
-- See: Z:\app\Theresa\Property Identity - Known Weaknesses - 2026-04-17.md
--
-- equity_partner logic:
--   SOT view: PMS-enriched (current investor), falls back to stage table
--   Timeline view: historical rows (disposition_date NOT NULL) ALWAYS use
--     the stage table's per-tenure equity_partner. PMS enrichment only
--     applies to current rows (disposition_date IS NULL). This prevents
--     a current-state LivCor/BX label from masking a historical Olympus
--     tenure (e.g. Mirador 330: Olympus 2017-2024, then BX 2024+).
-- ==========================================================================

CREATE OR REPLACE VIEW web_ai.vw_property_source_of_truth AS
SELECT reop.property_id AS property_code,
        CASE
            WHEN (ip.property_name IS NULL) THEN reop.property_name
            ELSE ip.property_name
        END AS community_name,
    (reop.year_built)::integer AS year_built,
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
            WHEN (ip.investor IS NULL) THEN reop.equity_partner
            WHEN ((ip.onsiteid IS NOT NULL) AND ((ip.investor)::text ~~* '%BLACKSTONE/LIVCOR%'::text)) THEN 'Livcor'::character varying
            WHEN ((ip.onsiteid IS NOT NULL) AND ((ip.investor)::text ~~* '%3RD PARTY MANAGER%'::text)) THEN '3rd Party Manager'::character varying
            WHEN ((ip.onsiteid IS NOT NULL) AND ((ip.investor)::text ~~* '%LIVCOR%'::text)) THEN 'Livcor'::character varying
            WHEN ((ip.onsiteid IS NOT NULL) AND ((ip.investor)::text ~~* '%ARTEMIS%'::text)) THEN 'Artemis'::character varying
            WHEN (ip.onsiteid IS NOT NULL) THEN ip.investor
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
    reop.*::analytics.dim_real_estate_owned_managed_property_stage AS reop,
    reop.js_name,
    COALESCE(m.property_mapped_id, reop.property_id) AS pms_property_code
   FROM (((SELECT DISTINCT ON (property_id) * FROM analytics.dim_real_estate_owned_managed_property_stage ORDER BY property_id, insert_at DESC NULLS LAST) reop
     LEFT JOIN analytics.dim_map_recap_finincials_property m ON (((m.property_id = reop.property_id) AND (m.property_id <> m.property_mapped_id))))
     LEFT JOIN analytics.vw_bi_dim_info_property ip ON ((ip.entity_id = COALESCE(m.property_mapped_id, reop.property_id))));
