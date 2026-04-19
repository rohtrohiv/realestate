-- sql/exposure_drill_through_v2.sql
-- Exposure drillthrough rebuild (Path A). Supports point-in-time queries via
-- insert_date::date. Approach B semantics (inner-join to availability) — view
-- contains only exposed-unit rows. Python computes total-unit denominator
-- separately from analytics.vw_bi_dim_unit.
--
-- Source tiers:
--   'snapshot'         — analytics.fact_availability_history_snapshot (2024-05-01+)
--   'history_degraded' — analytics.fact_availability_history (2023-06-23 -> 2024-04-30)
--
-- Derived date fields (days_on_market, turn_time, mr_day_variance, etc.) anchor on
-- insert_date::date instead of CURRENT_DATE for historical accuracy.
--
-- NOTE on ownership: this view is owned by the Django app role (olympus_ai) rather
-- than web_ai_schema_admins because the admins role lacks SELECT on the analytics
-- schema. The CREATE TABLE memory rule (SET ROLE web_ai_schema_admins) does not
-- apply here — views need the owner to have SELECT on underlying tables at both
-- creation and runtime. Grants below expose the view to admins and readers.

-- Materialized because the underlying CTEs (flr_ranked window over 218k rows,
-- vw_property_source_of_truth unique/sort) re-execute per query and add ~2s
-- even for single-day filters. Matches the storage model of the current live
-- MV (web_ai.total_unit_occupancy_drill_through). Refreshed nightly.
DROP VIEW IF EXISTS web_ai.exposure_drill_through_v2;
DROP MATERIALIZED VIEW IF EXISTS web_ai.exposure_drill_through_v2;

CREATE MATERIALIZED VIEW web_ai.exposure_drill_through_v2 AS
WITH avail_source AS (
    SELECT s.availability_history_id, s.insert_date, s.site_id_property_unit_number,
           s.move_out_date, s.days_vacant, s.make_ready_date, s.scheduled_move_in,
           s.lease_rent, s.name, s.comment, s.type, s.break_or_skip, s.features,
           s.condition, s.vacated, s.date_available, s.term,
           s.monthly_effective_rent, s.best_price_term, s.best_price_monthly_effective_rent,
           'snapshot'::text AS source_tier
    FROM analytics.fact_availability_history_snapshot s
    UNION ALL
    SELECT h.availability_history_id, h.insert_date, h.site_id_property_unit_number,
           h.move_out_date, h.days_vacant, h.make_ready_date, h.scheduled_move_in,
           h.lease_rent, h.name, h.comment, h.type, h.break_or_skip, h.features,
           h.condition, h.vacated, h.date_available, h.term,
           h.monthly_effective_rent, h.best_price_term, h.best_price_monthly_effective_rent,
           'history_degraded'::text
    FROM analytics.fact_availability_history h
    WHERE h.insert_date::date < DATE '2024-05-01'
),
fah AS (
    SELECT a.*,
        CASE WHEN a.type ~~ '%NTV%'    THEN 'On Notice'::varchar
             WHEN a.type ~~ '%Vacant%' THEN 'Vacant'::varchar
             ELSE a.type::varchar END AS "Unit Condition",
        CASE WHEN a.type ~~ '%Not Leased%' THEN 'Not Leased'::text
             WHEN a.type ~~ '%Leased%' AND a.type !~~ '%Not Leased%' THEN 'Leased'::text
             ELSE NULL::text END AS "Leased/Not Leased",
        CASE WHEN a.type ~~ '%Not Ready%' THEN 'Not Ready'::text
             WHEN a.type ~~ '%Ready%' AND a.type !~~ '%Not Ready%' THEN 'Ready'::text
             WHEN a.type ~~ '%NTV%' THEN 'On Notice'::text
             ELSE NULL::text END AS "Vacant Status",
        CASE WHEN a.type ~~ '%Not Leased%' THEN 1 ELSE 0 END AS unit_available_flag,
        (a.insert_date - INTERVAL '1 day')                  AS available_as_of_update,
        CASE WHEN a.make_ready_date IS NULL OR a.make_ready_date >= a.insert_date::date THEN NULL::int
             ELSE a.insert_date::date - a.make_ready_date END AS days_on_market,
        CASE WHEN a.make_ready_date IS NOT NULL AND a.insert_date::date < a.make_ready_date
             THEN a.make_ready_date::timestamp without time zone - a.insert_date
             ELSE NULL::interval END AS days_until_vacant,
        CASE WHEN flr.effrent_formatted IS NULL THEN 0::numeric
             WHEN a.type ~~* '%Vacant Not Leased%' THEN a.best_price_monthly_effective_rent::numeric - flr.effrent_formatted::numeric
             WHEN a.type ~~* '%Vacant Leased%'     THEN a.lease_rent::numeric                       - flr.effrent_formatted::numeric
             WHEN a.type ~~* '%NTV Not Leased%'    THEN a.best_price_monthly_effective_rent::numeric - flr.effrent_formatted::numeric
             WHEN a.type ~~* '%NTV Leased%'        THEN a.lease_rent::numeric                       - flr.effrent_formatted::numeric
             ELSE 0::numeric END AS forecasted_trade_out,
        CASE WHEN a.type ~~ '%Not Ready%' AND a.make_ready_date < a.insert_date::date THEN 1 ELSE 0 END AS not_ready_past_dates,
        COALESCE(a.make_ready_date, a.insert_date::date) - a.move_out_date AS turn_time,
        flr.effrent_formatted AS last_effrent,
        flr.move_out_reason
    FROM avail_source a
    LEFT JOIN analytics.vw_fact_lease_report flr
      ON flr.site_id_property_unit_number = a.site_id_property_unit_number
     AND a.move_out_date = COALESCE(flr."ActualMoveOutDate", flr."MoveOutNoticeDate")
),
dim_unit AS (
    SELECT site_id_property_unit_number, unit_number, bedrooms_bathrooms, floor_level,
           floor_plan, amenties_cost,
           CASE WHEN amenties_cost IS NULL THEN 'N/A'::text
                ELSE '$ ' || amenties_cost::text END AS amenities_formatted
    FROM analytics.vw_bi_dim_unit
),
-- recap_current: per-community resolver that is INDEPENDENT of the direction
-- of property_id vs property_mapped_id in dim_map_recap_finincials_property.
-- The raw table uses inconsistent semantics across rows (for some communities
-- property_id is the current code, for others it is the historical alias).
-- Truth comes from sold_date: the row(s) with sold_date IS NULL belong to the
-- currently-owned tenure. Town Center has two such rows (parallel aliases,
-- no historical transition); tiebreak on smallest property_id to match
-- vw_property_source_of_truth's canonical code.
recap_current AS (
    SELECT property_id, property_name,
           FIRST_VALUE(property_id) OVER (
               PARTITION BY property_name
               ORDER BY CASE WHEN sold_date IS NULL THEN 0 ELSE 1 END, property_id
           ) AS current_property_id
    FROM analytics.dim_map_recap_finincials_property
    WHERE property_name IS NOT NULL
),
dim_info_property_base AS (
    SELECT COALESCE(m.property_mapped_id, vw.property_code) AS property_code_join,
           vw.property_code, vw.community_name, vw.equity_partner,
           vw.regional_vp_sr_vp AS "Regional VP  | Sr. VP",
           vw.regional_area_manager, vw.business_manager,
           -- Display string: collapse any alias/historical code to the current
           -- property_id via recap_current. Falls back to vw.property_code for
           -- non-recap properties (rc is NULL for them).
           (COALESCE(rc.current_property_id, vw.property_code)::text || '-' || vw.community_name::text) AS property_code_with_community_name,
           row_number() OVER (PARTITION BY COALESCE(m.property_mapped_id, vw.property_code)
               ORDER BY CASE WHEN m.property_mapped_id IS NOT NULL THEN 0 ELSE 1 END, vw.property_code) AS rn
    FROM web_ai.vw_property_source_of_truth vw
    LEFT JOIN analytics.dim_map_recap_finincials_property m
      ON vw.property_code = m.property_id AND m.property_mapped_id <> m.property_id
    LEFT JOIN recap_current rc
      ON vw.property_code = rc.property_id
    WHERE vw.property_code IS NOT NULL
),
dim_info_property AS (
    SELECT * FROM dim_info_property_base WHERE rn = 1
),
flr_ranked AS (
    SELECT flr.site_id_property_unit_number, flr."LeaseStartDate", flr.formatted_term,
           row_number() OVER (PARTITION BY flr.site_id_property_unit_number, flr."LeaseStartDate"
                              ORDER BY flr.formatted_term) AS rn
    FROM analytics.vw_bi_fact_lease_report flr
    WHERE flr.formatted_term IS NOT NULL
),
fact_lease_all_units AS (
    SELECT vb.site_id_property_unit_number, vb.lease_rent, vb.market_rent,
           fr.formatted_term AS term, vb.effective_rent, vb.lease_end, vb.lease_start,
           vb.move_in, vb.name
    FROM analytics.vw_bi_fact_lease_all_units vb
    LEFT JOIN flr_ranked fr
      ON fr.site_id_property_unit_number = vb.site_id_property_unit_number
     AND fr."LeaseStartDate" = vb.lease_start AND fr.rn = 1
)
SELECT DISTINCT
    dip.community_name, dip.property_code, dip.property_code_with_community_name,
    dm.unit_number AS unit, dm.floor_plan AS "Floor Plan",
    dm.bedrooms_bathrooms AS "Beds/Baths", dm.amenities_formatted AS "Amenity Value",
    flau.move_in AS "Move In", flau.lease_start AS "Lease Start",
    flau.lease_end AS "Lease End", flau.term AS "Lease Term",
    flau.name AS "Resident Name", flau.effective_rent AS "Effective Rent",
    flau.market_rent AS "Market Rent", dm.site_id_property_unit_number,
    dip."Regional VP  | Sr. VP", dip.regional_area_manager,
    dip.business_manager, dip.equity_partner,
    fah.best_price_monthly_effective_rent, fah.best_price_term, fah.make_ready_date,
    fah.insert_date, fah.last_effrent, fah.type, fah.lease_rent,
    fah."Leased/Not Leased", fah.monthly_effective_rent, fah.move_out_date,
    fah.move_out_reason, fah."Unit Condition", fah."Vacant Status",
    fah.turn_time, fah.not_ready_past_dates, fah.forecasted_trade_out,
    fah.days_until_vacant, fah.days_on_market,
    fah."Unit Condition" AS unit_condition,
    fah.unit_available_flag, fah.days_vacant, fah.available_as_of_update,
    fah.scheduled_move_in,
    CASE WHEN fah.not_ready_past_dates = 1 THEN fah.make_ready_date - fah.insert_date::date
         ELSE NULL::int END AS mr_day_variance,
    CASE WHEN fah.not_ready_past_dates = 1 THEN 'Not Ready / Past Date'::varchar
         ELSE fah.type::varchar END AS type_not_ready_past_dates,
    CASE WHEN fah."Vacant Status" = 'Ready' AND fah."Leased/Not Leased" = 'Not Leased'
           AND fah.days_on_market > 30 THEN 1 ELSE 0 END AS unit_vacant_over_30,
    dm.floor_level,
    fah.source_tier
FROM fah
JOIN dim_unit dm
  ON dm.site_id_property_unit_number = fah.site_id_property_unit_number
LEFT JOIN fact_lease_all_units flau
  ON flau.site_id_property_unit_number = dm.site_id_property_unit_number
LEFT JOIN dim_info_property dip
  ON split_part(dm.site_id_property_unit_number, '-', 2)::int = dip.property_code_join
WHERE dip.equity_partner <> 'Livcor'
  AND dip.equity_partner IS NOT NULL
  AND lower(dm.floor_plan) !~~ '%retail%';

CREATE INDEX IF NOT EXISTS ix_exposure_drill_v2_insert_date
    ON web_ai.exposure_drill_through_v2 ((insert_date::date));
CREATE INDEX IF NOT EXISTS ix_exposure_drill_v2_property
    ON web_ai.exposure_drill_through_v2 (property_code);
CREATE INDEX IF NOT EXISTS ix_exposure_drill_v2_sipu
    ON web_ai.exposure_drill_through_v2 (site_id_property_unit_number);

ANALYZE web_ai.exposure_drill_through_v2;

GRANT SELECT ON web_ai.exposure_drill_through_v2 TO web_ai_schema_admins;
