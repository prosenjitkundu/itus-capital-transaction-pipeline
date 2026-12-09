# Itus Capital — Client Transaction Data Pipeline

Ingests six months of PMS/AIF client trades from a messy CSV into PostgreSQL, cleans them with a full audit trail, and exposes a small FastAPI for distributor summaries, client history, and data-quality review.

If you only have five minutes: start Postgres, run the ingest script, hit `/docs`. The interesting engineering is in the cleaning decisions and the schema notes below — those are the parts I would want a teammate to challenge.

---

## How to set up and run

You need Python 3.9+ and PostgreSQL.

```bash
# Postgres — Docker matches .env.example (itus/itus/itus_capital on :5432)
docker compose up -d

# Or use a local DB, then point DATABASE_URL at it
# createdb itus_capital

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env               # edit DATABASE_URL if needed
python scripts/ingest.py           # load + clean the CSV
uvicorn app.main:app --reload      # http://127.0.0.1:8000/docs
```

Expected ingest output (approx.): `293` source rows → `285` loaded transactions, `8` duplicates dropped, `8` distributors, `54` clients.

Useful checks once the server is up (full request/response examples are under [API endpoints](#api-endpoints)):

```bash
curl http://127.0.0.1:8000/distributors/summary
curl http://127.0.0.1:8000/clients/PMS-026/transactions
curl http://127.0.0.1:8000/data-quality
curl http://127.0.0.1:8000/reports/negative-flows.txt
```

The business question also runs without the API:

```bash
python scripts/negative_flows.py
python scripts/negative_flows.py --year 2026 --month 10
```

---

## Schema design

The CSV is flat. The database is not — it mirrors how the business talks about the data: **a distributor covers client accounts, and accounts trade stocks**.

```
distributors 1 ──< * clients 1 ──< * transactions * >── 1 stocks
                      │
                      └── fund_type: PMS | AIF

data_quality_issues   (standalone audit log; no FK required)
```

### Tables and columns

#### `distributors`

One row per wealth firm after name normalisation.

| Column | Type | Constraints | Notes |
|--------|------|-------------|--------|
| `id` | `SERIAL` / `INTEGER` | PK | Surrogate key |
| `name` | `VARCHAR(128)` | `UNIQUE`, `NOT NULL` | Canonical name, e.g. `Anand Rathi Wealth` |

#### `clients`

One row per **account** (`PMS-xxx` / `AIF-xxx`), not per person.

| Column | Type | Constraints | Notes |
|--------|------|-------------|--------|
| `client_id` | `VARCHAR(32)` | PK | Account ID from the feed |
| `name` | `VARCHAR(128)` | `NOT NULL` | Display name (trimmed) |
| `fund_type` | `VARCHAR(8)` | `NOT NULL` | `PMS` or `AIF` |
| `distributor_id` | `INTEGER` | FK → `distributors.id`, `NOT NULL` | Owning distributor |

#### `stocks`

Instrument master, keyed by NSE-style code.

| Column | Type | Constraints | Notes |
|--------|------|-------------|--------|
| `stock_code` | `VARCHAR(32)` | PK | e.g. `RELIANCE`, `INFY` |
| `stock_name` | `VARCHAR(128)` | `NOT NULL` | e.g. `Reliance Industries Ltd` |

#### `transactions`

Cleaned trades. One row per unique `transaction_id` after dedupe.

| Column | Type | Constraints | Notes |
|--------|------|-------------|--------|
| `id` | `SERIAL` / `INTEGER` | PK | Surrogate key |
| `transaction_id` | `VARCHAR(32)` | `UNIQUE`, `NOT NULL` | Business trade ID (`TXN-…`) |
| `trade_date` | `DATE` | `NOT NULL`, indexed | Normalised calendar date |
| `client_id` | `VARCHAR(32)` | FK → `clients.client_id`, `NOT NULL` | Account that traded |
| `stock_code` | `VARCHAR(32)` | FK → `stocks.stock_code`, `NOT NULL` | Instrument |
| `transaction_type` | `VARCHAR(8)` | `NOT NULL` | `BUY` or `SELL` only |
| `quantity` | `NUMERIC(18,4)` | `NOT NULL` | Always **positive** |
| `price_per_unit` | `NUMERIC(18,4)` | `NOT NULL` | Unit price |
| `total_value` | `NUMERIC(18,2)` | `NOT NULL` | `round(qty × price, 2)` after cleaning |
| `source_row` | `INTEGER` | `NOT NULL` | 1-based CSV line that won the dedupe |

#### `data_quality_issues`

Audit of every cleaning decision from the last ingest.

| Column | Type | Constraints | Notes |
|--------|------|-------------|--------|
| `id` | `SERIAL` / `INTEGER` | PK | |
| `source_row` | `INTEGER` | `NOT NULL`, indexed | CSV line number (header = 1) |
| `transaction_id` | `VARCHAR(32)` | nullable | Null only if the row had no ID |
| `problem` | `TEXT` | `NOT NULL` | What was wrong |
| `action` | `TEXT` | `NOT NULL` | What we did about it |
| `severity` | `VARCHAR(16)` | `NOT NULL` | `info` \| `warning` \| `error` |
| `created_at` | `TIMESTAMPTZ` | default `now()` | Ingest timestamp |

### Why this shape

- **`client_id` is an account, not a person.** Rekha Pillai appears as both `PMS-012` and `AIF-012`. Same person, two products. Merging them would break fund-level reporting.
- **Distributor is normalised.** Free-text names (`A. Rathi Wealth` vs `Anand Rathi Wealth`, trailing spaces) would otherwise split one firm across two summary rows.
- **Transaction type is only `BUY` or `SELL`.** `PURCHASE`/`REDEMPTION` are aliases. Quantity is always positive; direction lives on the type column.
- **Data quality is a table, not a log file.** You can ask “what did we do to row 124?” without grepping stdout.
- **`source_row` stays on every transaction** so a loaded trade traces back to the CSV line that produced it.

### Metric definitions (used by distributor summary)

There is no mark-to-market feed, so “current value” is book value at transaction prices:

| Field | Meaning |
|-------|---------|
| `total_invested_value` | Σ BUY `total_value` |
| `total_current_value` | Invested − redemptions |
| `net_flows` | Purchases − redemptions |

With only trades (no NAV), current value and net flows coincide. Client running portfolio value uses the same signed cashflow logic, ordered by `trade_date`.

---

## API endpoints

Base URL: `http://127.0.0.1:8000`  
Interactive docs: `/docs`

### `GET /health`

Liveness check.

**Response `200`**

```json
{ "status": "ok" }
```

---

### `POST /ingest`

Full refresh: truncate cleaned tables, reload `CSV_PATH`, rewrite the data-quality audit.

**Response `200`**

```json
{
  "source_rows": 293,
  "loaded_transactions": 285,
  "rejected_rows": 0,
  "duplicate_rows_dropped": 8,
  "quality_issues": 240,
  "distributors": 8,
  "clients": 54
}
```

---

### `GET /distributors/summary`

Number of clients, invested value, current book value, and net flows — **grouped by distributor** for the full loaded period.

**Response `200`** — array of:

| Field | Type | Meaning |
|-------|------|---------|
| `distributor` | string | Canonical distributor name |
| `client_count` | int | Distinct accounts under that distributor |
| `total_invested_value` | decimal string | Σ BUY |
| `total_current_value` | decimal string | Invested − redemptions (book) |
| `net_flows` | decimal string | Purchases − redemptions |

```json
[
  {
    "distributor": "ASK Wealth Advisors",
    "client_count": 3,
    "total_invested_value": "1081869.20",
    "total_current_value": "172602.40",
    "net_flows": "172602.40"
  }
]
```

---

### `GET /clients/{client_id}/transactions`

Transaction history for one account, oldest → newest, with **running portfolio value** after each trade (`+BUY`, `−SELL`).

**Path params**

| Param | Example | Notes |
|-------|---------|--------|
| `client_id` | `PMS-026` | Must exist; otherwise `404` |

**Response `200`**

```json
{
  "client_id": "PMS-026",
  "client_name": "Venkat Mehta",
  "fund_type": "PMS",
  "distributor": "Waterfield Advisors",
  "transactions": [
    {
      "transaction_id": "TXN-10014",
      "trade_date": "2026-05-01",
      "stock_code": "RELIANCE",
      "stock_name": "Reliance Industries Ltd",
      "transaction_type": "BUY",
      "quantity": "25.0000",
      "price_per_unit": "2720.7100",
      "total_value": "68017.75",
      "running_portfolio_value": "68017.75"
    },
    {
      "transaction_id": "TXN-10064",
      "trade_date": "2026-05-07",
      "stock_code": "DIVISLAB",
      "stock_name": "Divi's Laboratories Ltd",
      "transaction_type": "SELL",
      "quantity": "50.0000",
      "price_per_unit": "3300.4400",
      "total_value": "165022.00",
      "running_portfolio_value": "-97004.25"
    }
  ]
}
```

**Response `404`** — unknown `client_id`:

```json
{ "detail": "Client 'PMS-999' not found" }
```

---

### `GET /data-quality`

Every issue found during the last ingest: CSV row, problem, and action taken.

**Response `200`** — array of:

| Field | Type | Meaning |
|-------|------|---------|
| `source_row` | int | CSV line number |
| `transaction_id` | string \| null | Trade ID when present |
| `problem` | string | What was wrong |
| `action` | string | What we did |
| `severity` | string | `info`, `warning`, or `error` |
| `created_at` | datetime | When ingest recorded it |

```json
[
  {
    "source_row": 2,
    "transaction_id": "TXN-10034",
    "problem": "Transaction type alias 'REDEMPTION'",
    "action": "Normalised to 'SELL'",
    "severity": "info",
    "created_at": "2026-12-07T17:38:48"
  },
  {
    "source_row": 4,
    "transaction_id": "TXN-10074",
    "problem": "Ambiguous date '03/08/2026' resolved via data-window fit",
    "action": "Interpreted as 2026-08-03 (day-first (window))",
    "severity": "info",
    "created_at": "2026-12-07T17:38:48"
  }
]
```

---

### `GET /reports/negative-flows`

Business question: *which distributors had net negative flows this month, and which of their clients redeemed?*

**Query params**

| Param | Type | Default | Notes |
|-------|------|---------|--------|
| `year` | int | latest in-window month | e.g. `2026` |
| `month` | int | latest in-window month | e.g. `10` |

Defaults to the latest month inside May–Oct 2026 for this sample (**2026-10**).

**Response `200`**

```json
{
  "month": "2026-10",
  "period_start": "2026-10-01",
  "period_end": "2026-10-31",
  "summary": "3 distributor(s) had net negative flows in 2026-10: Sanctum Wealth, Anand Rathi Wealth, Avendus Wealth Management.",
  "distributors_with_negative_flows": [
    {
      "distributor": "Sanctum Wealth",
      "net_flow": "-482582.20",
      "purchase_value": "730848.80",
      "redemption_value": "1213431.00",
      "redeeming_clients": [
        {
          "client_id": "AIF-002",
          "client_name": "Kishore Chandra",
          "fund_type": "AIF",
          "redemption_value": "594608.00",
          "redemption_count": 1
        }
      ]
    }
  ]
}
```

---

### `GET /reports/negative-flows.txt`

Same report as plain text for non-engineering readers (`Content-Type: text/plain`).

**Response `200`**

```text
Net Negative Flows Report
=========================
Period: 2026-10-01 → 2026-10-31 (2026-10)

3 distributor(s) had net negative flows in 2026-10: Sanctum Wealth, Anand Rathi Wealth, Avendus Wealth Management.

Distributor: Sanctum Wealth
  Purchases:    ₹730,848.80
  Redemptions:  ₹1,213,431.00
  Net flow:     ₹-482,582.20
  Clients who redeemed:
    • Kishore Chandra (AIF-002, AIF) — ₹594,608.00 across 1 redemption(s)
    • Sunita Verma (PMS-007, PMS) — ₹536,118.00 across 1 redemption(s)
    • Venkat Reddy (AIF-008, AIF) — ₹82,705.00 across 1 redemption(s)
...
```

---

## Data cleaning decisions

293 rows in, 285 unique trades kept. Everything below is also written into `data_quality_issues` during ingest.

### Dates — mixed formats, many ambiguous

The feed mixes `YYYY-MM-DD`, `DD/MM/YYYY`, `MM/DD/YYYY`, and dash variants. Values like `07/10/2026` are genuinely ambiguous.

I parse ISO first. When both sides are ≤12 I prefer **day-first** (Indian market convention for this dataset), unless that date falls outside May–Oct 2026 and the month-first reading falls inside — then I take the in-window one. Ambiguity is always flagged.

US month-first as a default would silently move a large share of trades across months. That felt like the wrong failure mode.

### Missing `client_id` (9 rows)

Blanks, `NULL`, and `N/A`. Where `(name, fund_type, distributor)` uniquely matched another row, I inferred the ID. Every case in this file had exactly one match. Dropping the trade would understate flows more than a careful backfill.

### Duplicate `transaction_id` (8 IDs)

Seven are exact copies — keep the first, drop the rest. `TXN-10223` appears once with a blank client ID and once as `AIF-008`; I keep the complete row. Both decisions are logged against the dropped source rows.

### Type aliases, whitespace, distributor spelling

`PURCHASE`→`BUY`, `REDEMPTION`→`SELL`. Trim names/distributors. Map `A. Rathi Wealth` → `Anand Rathi Wealth`. Without the last one, Anand Rathi is understated in every distributor report.

### Negative quantities (4 rows)

Signed quantity on a row that already has a BUY/SELL type. I take the absolute value and trust the type for direction. Leaving both would double-apply the sign and break Σ BUY − Σ SELL.

### `total_value ≠ qty × price` (3 rows)

Gaps are material (tens to hundreds of thousands). I recalculate `total_value = round(qty × price, 2)` and flag the original. Quantity and price are the atomic facts; a disagreeing derived total is almost certainly a feed bug.

### Same name, different accounts — do not merge

“Sanjay Desai” is `PMS-024` at Waterfield and `PMS-014` at Centrum. “Lakshmi Rao” is `PMS-031` at IIFL and `PMS-022` at ASK. Different distributors and IDs — treat as separate clients. Merging would invent a relationship the data does not support. (Contrast Rekha Pillai’s PMS+AIF pair at the *same* distributor, which is a legitimate multi-account person.)

---

## Business query

> Which distributors had net negative flows this month, and which of their clients redeemed?

**“This month”** defaults to the latest month inside the May–Oct 2026 window (October for this file). The sample has no November/December activity; using the wall-clock month would always return empty. One corrupt row dated `2027-02-15` is deliberately ignored when resolving that default.

For October 2026 the answer is:

| Distributor | Net flow | Clients who redeemed |
|-------------|----------|----------------------|
| Sanctum Wealth | −₹4,82,582 | Kishore Chandra (AIF-002), Sunita Verma (PMS-007), Venkat Reddy (AIF-008) |
| Anand Rathi Wealth | −₹3,88,889 | Gopal Pillai (PMS-029), Usha Menon (PMS-004), Nirmala Rajan (PMS-006), Meena Agarwal (AIF-019) |
| Avendus Wealth Management | −₹2,28,078 | Saroja Menon (PMS-010) |

Run `python scripts/negative_flows.py` (or hit `/reports/negative-flows.txt`) for the full rupee breakdown.

---

## What I would build next

If this were going into production, the first thing I would replace is **truncate-and-reload ingest**. An incremental path keyed by `transaction_id` + content hash (with soft-delete when a trade disappears from a re-file) is what ops actually need for daily feeds. After that: real NAV/current value from a pricing source, and a reviewed person-level identity layer for the ambiguous same-name cases.

---

## Things the business team should know

These are the findings I would put in a Slack message to ops/finance, not bury in a ticket:

1. **`A. Rathi Wealth` and `Anand Rathi Wealth` are almost certainly one firm.** Anyone querying the raw CSV will understate Anand Rathi until the feed is fixed.
2. **Three trades have `total_value` that does not equal qty × price** — `TXN-10163`, `TXN-10179`, `TXN-10246`. The gaps are large enough to move monthly flow numbers; worth an upstream check.
3. **Negative quantities on typed BUY/SELL rows** look like a signed-amount convention leaking into a typed export. Easy to miss in Excel; painful in reconciliations.
4. **Homonyms across distributors** (Sanjay Desai, Lakshmi Rao) will break any “unique clients by name” dashboard — either double-counting or false merges.
5. **Ambiguous dates are common.** One wrong locale assumption shifts trades across months.
6. **`TXN-10148` is dated 2027-02-15** and has a negative quantity. Loaded and flagged; excluded from the default “this month” so a single bad row cannot redefine the reporting period.

---

## Project layout

```
app/
  main.py                 FastAPI entry
  config.py               settings / .env
  database.py             engine + sessions
  models.py               SQLAlchemy schema
  schemas.py              response models
  api/routes.py           HTTP endpoints
  services/
    cleaning.py           normalisation + DQ decisions
    ingest.py             CSV → DB
    queries.py            reports + business query
scripts/
  ingest.py
  negative_flows.py
docker-compose.yml        local Postgres
client_transactions_may_oct_2026.csv
```
