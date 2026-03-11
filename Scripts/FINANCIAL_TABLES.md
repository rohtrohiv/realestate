# Financial Data Tables — Schema Documentation

**Database:** Olympus_Property (PostgreSQL on 10.200.155.5, schema: web_ai)
**Last Updated:** 2026-03-11

---

## Overview

Three tables store financial data imported from RealPage CSV reports. All three are per-property.

| Table | Rows | Properties | Purpose | Update Frequency |
|-------|------|------------|---------|-----------------|
| `budget_line_item` | 1,337,208 | 159 | Per-property monthly budget (forecast) | As needed / annually |
| `income_statement_actual` | 261,685 | 174 | Per-property trailing 12-month actuals | Daily |
| `income_statement_summary` | 23,858 | 183 | Per-property YoY annual totals + YTD comparison | Quarterly |

---

## Table 1: `budget_line_item`

**Django Model:** `dashboard.models.BudgetLineItem`
**Source File:** `0 - Budget Report YYYY (Oly.ai).csv`
**Import Command:** `python manage.py import_budget "file.csv" --year YYYY [--replace] [--dry-run]`
**Script:** `Scripts/import_budget.py`

### Description
Per-property, per-month budget forecast data. Each row is one account line item for one property in one month. Covers 2019–2026. Properties without budget data for a given year are excluded (e.g., 56 properties in 2019 vs ~120 in 2025/2026 as the portfolio grew).

### Fields

| Column | Type | Nullable | Description |
|--------|------|----------|-------------|
| `id` | BigAutoField | No | Primary key |
| `property_code` | CharField(20) | No | RealPage property code (e.g., "119", "120") |
| `property_name` | CharField(200) | No | Property name (e.g., "Olympus Waterford") |
| `total_units` | IntegerField | Yes | Total unit count for the property |
| `rentable_sqft` | IntegerField | Yes | Total rentable square footage |
| `year` | SmallIntegerField | No | Budget year (2019–2026) |
| `month` | SmallIntegerField | No | Month number (1–12) |
| `account_code` | CharField(30) | No | RealPage GL account code (e.g., "4010", "5515", "GROSS_INCOME") |
| `account_name` | CharField(200) | No | Account description (e.g., "Gross Potential Rent", "Payroll - Manager") |
| `category` | CharField(50) | No | Top-level category: `Income`, `Expense`, `CapEx`, `NOI` |
| `subcategory` | CharField(100) | No | Section grouping (e.g., "Payroll & Benefits", "Operating Revenue") |
| `is_summary_line` | BooleanField | No | True for subtotal/total rows (e.g., "Total Operating Expense") |
| `amount` | DecimalField(16,2) | No | Budget amount in dollars |
| `import_batch` | CharField(50) | No | Batch ID for tracking imports (e.g., "budget_20260311_081231") |
| `imported_at` | DateTimeField | No | Timestamp when row was imported (auto) |

### Unique Constraint
`(property_code, year, month, account_code)` — supports upsert on re-import.

### Indexes
- `property_code, year` (composite)
- `year, month` (composite)
- `category`
- `subcategory`

### Data by Year

| Year | Rows | Properties | Notes |
|------|------|------------|-------|
| 2019 | 100,308 | 56 | Earliest budget year |
| 2020 | 106,320 | 57 | |
| 2021 | 128,652 | 68 | |
| 2022 | 161,460 | 86 | |
| 2023 | 212,688 | 109 | |
| 2024 | 223,908 | 114 | |
| 2025 | 242,832 | 119 | |
| 2026 | 161,040 | 89 | Current year |

---

## Table 2: `income_statement_actual`

**Django Model:** `dashboard.models.IncomeStatementActual`
**Source File:** `NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv`
**Import Command:** `python manage.py import_income_statement "file.csv" [--dry-run]`
**Script:** `Scripts/import_daily_actuals.py`

### Description
Per-property actual (not forecast) income statement data from the trailing 12-month P&L report. Always contains 12 months of data ending at the current month. Each import replaces all existing data. The last column may be a partial month-to-date (MTD) value.

The source CSV does not include property codes — only property names. The import command builds a name-to-code lookup from `BudgetLineItem` and `IncomeStatementSummary` data.

### Fields

| Column | Type | Nullable | Description |
|--------|------|----------|-------------|
| `id` | BigAutoField | No | Primary key |
| `property_code` | CharField(20) | No | RealPage property code (derived from name lookup) |
| `property_name` | CharField(200) | Yes | Property name from the CSV |
| `total_units` | IntegerField | Yes | Total unit count for the property |
| `rentable_sqft` | IntegerField | Yes | Total rentable square footage |
| `year` | SmallIntegerField | No | Year of the data |
| `month` | SmallIntegerField | No | Month number (1–12) |
| `is_mtd` | BooleanField | No | True if this is a partial month-to-date column |
| `account_code` | CharField(30) | No | GL account code (e.g., "4010") or summary code (e.g., "GROSS_INCOME") |
| `account_name` | CharField(200) | No | Account description |
| `category` | CharField(50) | No | Top-level: `Income`, `Expense`, `CapEx`, `NOI`, `Debt` |
| `subcategory` | CharField(100) | No | Section grouping |
| `is_summary_line` | BooleanField | No | True for subtotal/total rows |
| `amount` | DecimalField(16,2) | No | Actual amount in dollars |
| `as_of_date` | DateField | Yes | "As Of" date from the report header |
| `import_batch` | CharField(50) | No | Batch ID (e.g., "actuals_20260311_072313") |
| `imported_at` | DateTimeField | No | Timestamp when row was imported (auto) |

### Unique Constraint
`(property_code, year, month, account_code, is_mtd)`

### Indexes
- `property_code`
- `year, month` (composite)
- `category`
- `account_code`

### Current Data
- 261,685 rows across 174 properties
- Covers Apr 2025 – Mar 2026 (trailing 12 months as of 2026-03-11)
- Refreshed daily — each import replaces all data

---

## Table 3: `income_statement_summary`

**Django Model:** `dashboard.models.IncomeStatementSummary`
**Source File:** `NP - IS Summary 2019 - 2025 w Period Comp (Oly.ai).csv`
**Import Command:** `python manage.py import_income_statement_summary "file.csv" [--dry-run]`
**Script:** `Scripts/import_quarterly_summary.py`

### Description
Per-property year-over-year income statement summary. Contains annual totals for key P&L line items across multiple years (2019–2025), plus year-to-date (YTD) comparison columns for the current and prior year. Some properties have fewer annual columns if they were acquired after 2019. Each import replaces all existing data.

### Fields

| Column | Type | Nullable | Description |
|--------|------|----------|-------------|
| `id` | BigAutoField | No | Primary key |
| `property_code` | CharField(20) | No | RealPage property code |
| `property_name` | CharField(200) | Yes | Property name |
| `total_units` | IntegerField | Yes | Total unit count |
| `rentable_sqft` | IntegerField | Yes | Total rentable square footage |
| `account_name` | CharField(200) | No | P&L line item name (e.g., "Net Operating Income", "Total Operating Revenue") |
| `category` | CharField(50) | No | Top-level: `Income`, `Expense`, `CapEx`, `NOI`, `Debt` |
| `year` | SmallIntegerField | No | Year of the data |
| `period_type` | CharField(12) | No | One of: `annual`, `ytd`, `prior_ytd` |
| `amount` | DecimalField(16,2) | No | Amount in dollars |
| `period_diff` | DecimalField(16,2) | Yes | YTD vs prior YTD dollar difference (only for `ytd` rows) |
| `period_pct_var` | DecimalField(10,2) | Yes | YTD vs prior YTD percentage variance (only for `ytd` rows) |
| `as_of_date` | DateField | Yes | "As Of" date from the report header |
| `import_batch` | CharField(50) | No | Batch ID |
| `imported_at` | DateTimeField | No | Timestamp when row was imported (auto) |

### Unique Constraint
`(property_code, account_name, year, period_type)`

### Indexes
- `property_code`
- `year, period_type` (composite)
- `category`

### Period Types

| Value | Description | Example |
|-------|-------------|---------|
| `annual` | Full calendar year actual | 2024 full year NOI |
| `prior_ytd` | Prior year, year-to-date through the "As Of" date | Jan 1 – Mar 11, 2025 |
| `ytd` | Current year, year-to-date through the "As Of" date | Jan 1 – Mar 11, 2026 |

### Account Names (25 line items per property per period)
- **Income:** Operating Revenue, Adjustment, Total Rental Income, Other Income, Retail and Commercial Income, Total Operating Revenue
- **Expense:** Acquisition & Placement Costs, Payroll & Benefits, General & Administrative, Management Fee, Marketing, Contract Services, Repair & Maintenance, Turnover Expense, Utility Expense, Insurance & Taxes, Total Operating Expense, Interest Expense, Partnership & Other Expenses
- **NOI:** Net Operating Income, Total Operating Cash Flow, Net Income, Adjusted Net Cash Flow
- **CapEx:** Capital Expenditures
- **Debt:** Mortgage Principal Reduction

---

## Relationships

```
┌─────────────────────────┐
│   budget_line_item      │──── property_code ──┐
│   (monthly forecast)    │                     │
└─────────────────────────┘                     │
                                                ├── Same property_code links
┌─────────────────────────┐                     │   all three tables to the
│ income_statement_actual │──── property_code ──┤   same physical property
│ (trailing 12mo actuals) │                     │
└─────────────────────────┘                     │
                                                │
┌─────────────────────────┐                     │
│income_statement_summary │──── property_code ──┘
│ (YoY annual + YTD)      │
└─────────────────────────┘
```

### Key Relationships

- **property_code** is the common key across all three tables (e.g., "119" = Olympus Waterford)
- **account_code** links `budget_line_item` and `income_statement_actual` at the GL detail level (e.g., "4010" = Gross Potential Rent)
- **account_name** in `income_statement_summary` corresponds to the `subcategory` / summary line items in the other two tables (e.g., "Total Operating Revenue", "Net Operating Income")
- **category** values (`Income`, `Expense`, `CapEx`, `NOI`, `Debt`) are consistent across all three tables

### Budget vs Actual Comparison
To compare budget to actual for a property in a given month:
```sql
-- Budget for property 119, Jan 2026, account 4010
SELECT amount FROM budget_line_item
WHERE property_code = '119' AND year = 2026 AND month = 1 AND account_code = '4010';

-- Actual for the same
SELECT amount FROM income_statement_actual
WHERE property_code = '119' AND year = 2026 AND month = 1 AND account_code = '4010';
```

### YoY Trend for a Property
```sql
-- NOI trend for property 119 across all years
SELECT year, period_type, amount
FROM income_statement_summary
WHERE property_code = '119' AND account_name = 'Net Operating Income'
ORDER BY year, period_type;
```

---

## Source Files & Update Schedule

| File | Location | Frequency | Import Script |
|------|----------|-----------|---------------|
| `NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv` | `Z:\BI_Reports\Financial Data\` | Daily | `Scripts/import_daily_actuals.py` |
| `NP - IS Summary 2019 - 2025 w Period Comp (Oly.ai).csv` | `Z:\BI_Reports\Financial Data\` | Quarterly | `Scripts/import_quarterly_summary.py` |
| `0 - Budget Report YYYY (Oly.ai).csv` | `Z:\BI_Reports\Financial Data\` | As needed | `Scripts/import_budget.py` |

---

## Category Reference

| Category | Description | Example Account Names |
|----------|-------------|----------------------|
| `Income` | Revenue line items | Gross Potential Rent, Fees - Late Payment, Pet Rent |
| `Expense` | Operating expenses | Payroll - Manager, Repair & Maintenance, Insurance |
| `NOI` | Net operating income & cash flow summaries | Net Operating Income, Total Operating Cash Flow |
| `CapEx` | Capital expenditure items | Carpet, Appliances, HVAC, Roof |
| `Debt` | Debt service items | Mortgage Principal Reduction |
