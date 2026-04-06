# Migration: analytics.dim_info_property → web_ai.vw_property_source_of_truth

**Date:** 2026-03-25
**Purpose:** Move all references from `analytics.dim_info_property` to `web_ai.vw_property_source_of_truth` so the app only reads from `web_ai` schema.

## Column Mapping

| analytics.dim_info_property | web_ai.vw_property_source_of_truth |
|---|---|
| `property_number` | `property_code` |
| `property_name` | `community_name` |
| `units` | `unit_count` |
| `investor` | `equity_partner` |
| `sold_date` | `original_sold_date` |
| `city` | `city` (same) |
| `state` | `state` (same) |
| `street_address` | `street_address` (same) |
| `acquisition_date` | `acquisition_date` (same) |
| `original_acquisition_date` | *(no equivalent)* |
| `original_sold_date` | `original_sold_date` (same) |

## Changes Log

| # | File | Line | Page/Feature | Status |
|---|---|---|---|---|
| 1 | dashboard/views.py | 17030 | Demographics — property city/state/units lookup | DONE |
| 2 | dashboard/views.py | 18021 | Renewal Tracking — property info join | DONE |
| 3 | dashboard/views.py | 18090 | Renewal Tracking — renewal offer analysis | DONE |
| 4 | dashboard/views.py | 18819 | Financial Reporting — property lookup | DONE |
| 5 | dashboard/views.py | 19316 | Dashboard — renewal tracking property breakdown | DONE |
| 6 | dashboard/views.py | 19455 | Dashboard — renewal unit breakdown subquery | DONE |
| 7 | dashboard/views.py | 19608 | Dashboard — renewal unit detail query | DONE |
| 8 | dashboard/views.py | 19947 | Dashboard — renewal tracking agents lookup | DONE |
| 9 | dashboard/views.py | 20198 | Overview — activity feed move-ins | DONE |
| 10 | dashboard/views.py | 20232 | Overview — activity feed move-outs | DONE |
| 11 | dashboard/views.py | 20372 | Overview — same-store acquisition data | DONE |
| 12 | dashboard/views.py | 20380 | Overview — same-store SQL query | DONE (part of #11) |
| 13 | dashboard/views.py | 20979 | Overview — same-store recap property detection | DONE |
| 14 | dashboard/views.py | 21155 | Overview — same-store exclusion name mapping | DONE |
| 15 | dashboard/views.py | 23341 | Market Rent — portfolio map properties | DONE |
| 16 | dashboard/views.py | 25043 | Overview Verification — active property filter | DONE |
| 17 | dashboard/financial_data_builder.py | 419 | Financial data builder — city/state fallback | DONE |
| 18 | dashboard/financial_data_builder.py | 425 | Financial data builder — SQL query | DONE (part of #17) |
| 19 | dashboard/renewal_tracking_verifier.py | 267 | Renewal tracking verifier — property map | DONE |
| 20 | dashboard/management/commands/research_market_rents.py | 212 | Market rent research — city/state/address | DONE |
| 21 | dashboard/management/commands/research_market_rents.py | 217 | Market rent research — SQL query | DONE (part of #20) |
| 22 | dashboard/views.py | 17035 | Demographics — SQL query (same as #1) | DONE (part of #1) |
