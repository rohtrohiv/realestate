66 objects imported automatically (use -v 2 for details).

CREATE OR REPLACE VIEW analytics.vw_bi_dim_info_property AS
 SELECT DISTINCT prop.entity_id,
    prop.entity_name,
    prop.status,
    prop.open_books_from,
    prop.federal_id,
        CASE
            WHEN unit.property_name::text ~~* '%luzano%'::text THEN prop.property_name
            ELSE unit.property_name
        END AS property_name,
    unit.property_number,
    prop.build_year,
    prop.acquisition_date,
    prop.sold_date,
    prop.tax_id_number,
    prop.onsiteid,
    prop.costar_property_number,
    prop.direct_dial_ext,
        CASE
            WHEN prop.onsiteid IS NOT NULL AND prop.investor IS NULL THEN 'Olympus'::character varying
            WHEN prop.onsiteid IS NOT NULL AND prop.investor::text ~~* '%BLACKSTONE/LIVCOR%'::text THEN 'Livcor'::character varying
            WHEN prop.onsiteid IS NOT NULL AND prop.investor::text ~~* '%3RD PARTY MANAGER%'::text THEN '3rd Party Manager'::character varying
            WHEN prop.onsiteid IS NOT NULL AND prop.investor::text ~~* '%LIVCOR%'::text THEN 'Livcor'::character varying
            WHEN prop.onsiteid IS NOT NULL AND prop.investor::text ~~* '%ARTEMIS%'::text THEN 'Artemis'::character varying
            WHEN prop.onsiteid IS NOT NULL THEN prop.investor
            ELSE NULL::character varying
        END AS investor,
    prop.legal_entity_name,
    prop.property_email_address,
    prop.web_address,
    prop.units,
    prop.street_address,
    prop.city,
    prop.state,
    prop.zip_code,
    prop.fax,
    prop.phone,
    prop.business_manager,
    prop.bm_email_address,
    prop.asst_manager,
    prop.lead_maintenance,
    prop.regional_director,
    prop.senior_regional AS regional_vp_sr_vp,
        CASE
            WHEN prop.regional_area_manager::text = 'None'::text THEN prop.senior_regional
            ELSE prop.regional_area_manager
        END AS regional_area_manager,
    prop.accounts_payable,
    prop.property_accountant,
    prop.rmt,
    prop.comments,
    prop.insert_date,
    prop.modified_date,
    unit.property_name AS property_name2,
    prop.regional_area_manager AS regional_manager,
    prop.original_sold_date,
    prop.original_acquisition_date
   FROM analytics.dim_info_property prop
     JOIN analytics.dim_unit unit ON prop.entity_id = unit.property_number
  WHERE COALESCE(prop.original_acquisition_date, prop.acquisition_date) IS NOT NULL AND prop.original_sold_date IS NULL AND (prop.entity_id <> ALL (ARRAY[136]));
