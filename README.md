# TariffDesk

Tariff repricing toolkit for SMB importers. Three tools that answer the questions every US importer is asking right now:

- **What is my real landed cost?** (HTS lookup + duty calculation)
- **Which products do I need to reprice, and by how much?** (catalog repricing)
- **Is my supplier's price hike actually justified by the tariff?** (supplier verification)

Built on the [USITC HTS public API](https://hts.usitc.gov) — no API key required.

---

## Setup

### Desktop app (recommended)

**Run from source:**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-ui.txt
python -m app.main
```

**Build a standalone installer** (no Python required on the end user's machine):

```bash
pip install -r requirements.txt
pip install -r requirements-ui.txt
python build.py            # produces dist/TariffDesk.app (macOS) or dist/TariffDesk/ (Win/Linux)
python build.py --dmg      # macOS only: also wraps in a .dmg drag-install image
```

The build must be run on the target platform (build on Mac → Mac app, build on Windows → Windows exe).

**Requirements:** Python 3.10+, macOS / Windows / Linux.
- macOS: WebKit is built into the OS — no extras needed.
- Windows: WebView2 runtime required (ships with Windows 11 and most updated Windows 10 installs; bootstrapper available from Microsoft).

### Python library only (CLI / scripting)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**Requirements:** Python 3.10+, `httpx`, `openpyxl`

---

## Modules

### 1. `hts_client.py` — HTS code lookup

Search the 2026 Harmonized Tariff Schedule and retrieve duty rates for any HTS code.

```bash
# Search by product description
python hts_client.py search "cotton t-shirt" --classifiable-only

# Get rates for a specific HTS code (returns full chapter context)
python hts_client.py rates 8712.00.25.00

# Look up a single exact code
python hts_client.py lookup 8712.00.25.00

# Check current HTS revision
python hts_client.py release
```

Rate fields returned per entry:
- **General** — MFN / Column 1 rate (applies to most countries)
- **Special** — FTA/GSP rates (e.g. `Free (AU,KR,...)`, `2.75% (JP)`)
- **Other** — Column 2 rate (Russia, Cuba, North Korea, Belarus)

---

### 2. `landed_cost.py` — Landed cost calculator

Computes the true all-in cost per unit including MFN/FTA duty, Section 301 / Chapter 99 additional tariffs, freight, insurance, and broker fee. Uses FOB as the dutiable value basis (US CBP standard).

```bash
# Single shipment
python landed_cost.py calc 8712.00.25.00 \
    --cost 45 --qty 500 --origin CN --freight 1200

# Compare sourcing across multiple countries
python landed_cost.py compare 8712.00.25.00 \
    --source CN:45 VN:52 TW:58 KR:55 MX:50 \
    --qty 500 --freight 1200

# JSON output for integration
python landed_cost.py calc 8712.00.25.00 --cost 45 --qty 500 --origin CN --json
```

**Tariff handling:**

| Scenario | How it's handled |
|---|---|
| MFN (most countries) | Column 1 General rate |
| FTA partner (KR, AU, SG, etc.) | Pulls rate from Special column |
| China | Column 1 General + Section 301 Ch. 99 overlay (`9903.88.XX`) |
| Mexico / Canada | Column 1 General + USMCA Ch. 99 overlay (`9903.01.XX`) |
| Column 2 (Russia, Cuba, etc.) | Other rate column |

**Python API:**

```python
from landed_cost import calculate, compare_sourcing

result = calculate(
    hts_code="8712.00.25.00",
    unit_cost_usd=45.00,
    quantity=500,
    origin_country="CN",
    freight_total_usd=1200,
)
print(result.unit_landed_cost)   # 61.65
print(result.effective_duty_rate_pct)  # 30.5

# Compare sources
results = compare_sourcing(
    hts_code="8712.00.25.00",
    unit_cost_by_country={"CN": 45, "VN": 52, "KR": 55},
    quantity=500,
    freight_total_usd=1200,
)
# sorted cheapest landed cost first
```

---

### 3. `catalog_reprice.py` — Batch catalog repricing

Reads a product catalog (CSV or Excel), fetches live tariff data for every SKU in parallel, and produces a repriced catalog showing exactly what to change to hit your target margin.

```bash
# Generate a sample catalog to use as a template
python catalog_reprice.py --sample > my_catalog.csv

# Reprice (outputs color-coded Excel with a Summary sheet)
python catalog_reprice.py my_catalog.csv --margin 50 --out repriced.xlsx

# Custom defaults
python catalog_reprice.py catalog.csv \
    --margin 45 --freight 3.00 --broker 200 --out repriced.csv

# Console summary only, no file output
python catalog_reprice.py catalog.csv --summary-only
```

**Input columns:**

| Column | Required | Description |
|---|---|---|
| `sku` | ✓ | Product identifier |
| `hts_code` | ✓ | 8 or 10-digit HTS code |
| `origin_country` | ✓ | ISO-2 country code |
| `unit_cost_usd` | ✓ | FOB price per unit |
| `current_price_usd` | — | Current retail/wholesale price |
| `target_margin_pct` | — | Per-SKU margin override |
| `freight_per_unit_usd` | — | Allocated freight cost per unit |
| `weight_kg` | — | Unit weight (for specific-rate duties) |
| `quantity` | — | Units in shipment (used for broker fee amortization and order-level totals) |

**Output Excel** — two sheets:
- **Repriced Catalog** — all input columns plus `landed_cost_usd`, `effective_duty_pct`, `required_price_usd`, `price_change_pct`, `total_landed_cost`, `total_required_revenue`, and `action` (color-coded: red = RAISE, green = LOWER)
- **Summary** — counts by action, average effective duty rate, total revenue gap (quantity-weighted)

Runs 8 parallel HTS lookups by default. A 200-SKU catalog typically completes in under 15 seconds.

---

### 4. `supplier_verify.py` — Supplier cost verification

Answers: *"My supplier raised their price and blamed tariffs — is that justified?"*

The tariff is paid by the US importer, not the foreign supplier. A supplier has no inherent reason to raise their FOB price when US tariffs increase — but many do opportunistically. This tool quantifies exactly how much of a price increase is tariff-justified vs. supplier padding.

```bash
# Single quote verification
python supplier_verify.py verify \
    --hts 8712.00.25.00 --origin CN \
    --old-fob 45 --new-fob 58 --freight 2.50

# Tariff changed (wasn't zero before) — provide the old rate
python supplier_verify.py verify \
    --hts 6109.10.00.12 --origin CN \
    --old-fob 8.50 --new-fob 10.00 --old-tariff 16.5 --freight 0.80

# Generate sample batch CSV
python supplier_verify.py --sample > supplier_quotes.csv

# Batch verify multiple suppliers
python supplier_verify.py batch supplier_quotes.csv --out verification.xlsx
```

**Batch input columns:** `sku`, `supplier`, `product_name`, `hts_code`, `origin_country`, `old_fob`, `new_fob`, and optionally `old_tariff_pct`, `freight_per_unit`, `quantity`

**How the math works:**

The tool computes three landed cost scenarios side by side:

| Column | What it represents |
|---|---|
| **Old** | Your landed cost before any tariff change, at the old FOB price |
| **Justified** | What your landed cost *should* be today — same FOB price, but with the new tariff applied |
| **Quoted** | What your landed cost actually is at the supplier's new FOB price |

The difference between **Quoted** and **Justified** is the **supplier padding** — the extra cost above and beyond what the tariff alone requires.

> **Key principle:** US import tariffs are paid by the US importer at the border, not by the foreign supplier. When a supplier raises their FOB (factory-gate) price citing tariffs, they are passing on a cost they don't actually bear. Any FOB increase is the supplier improving their own margin — it has nothing to do with what you owe CBP.

**Verdict tiers:**

| Verdict | What it means | What to do |
|---|---|---|
| `JUSTIFIED` | The supplier's FOB price did not change, or the increase is entirely within the tariff impact. No padding detected. | No action needed. |
| `MINOR_PADDING` | The supplier's increase is ≤5% above what the tariff alone justifies. | Likely currency movement or rounding. Not worth escalating. |
| `MODERATE_PADDING` | The increase is 5–20% above justified. The supplier is capturing some extra margin under tariff cover. | Worth a negotiation conversation. Point to the "Justified" column as your baseline. |
| `EXCESSIVE_PADDING` | The increase is >20% above justified. The supplier is using tariffs as cover for a significant margin grab. **This is not a program error** — it is a business warning. | Negotiate hard using the breakdown as evidence, or get competing quotes. |
| `NO_TARIFF_APPLIES` | There is no duty on this HTS code and origin country, so the tariff cannot justify any price increase at all. The entire FOB increase is opportunistic. | The supplier's tariff explanation is factually incorrect. Use the output as evidence in your negotiation. |
| `ERROR` | The HTS code could not be resolved or the calculation failed. | Check the HTS code and origin country, then re-run. |

---

## Data source

All tariff data comes from the **USITC Harmonized Tariff Schedule** at [hts.usitc.gov](https://hts.usitc.gov) — the official US government HTS database, updated with each revision. Currently on **2026 HTS Revision 5**.

The API (`hts.usitc.gov/reststop/`) is free, requires no authentication, and is the same backend powering the official USITC search tool. It is not formally documented, so a caching layer is recommended for production use.

---

## Project structure

```
tariffdesk/
├── app/
│   ├── main.py          # PyWebView launcher (desktop entry point)
│   ├── api.py           # FastAPI backend (served on 127.0.0.1 only)
│   └── ui/
│       ├── index.html   # Single-page UI
│       ├── style.css    # Design system
│       └── app.js       # UI logic (no framework dependencies)
├── hts_client.py        # USITC HTS API wrapper + search/lookup
├── landed_cost.py       # Landed cost calculator + sourcing comparison
├── catalog_reprice.py   # Batch catalog repricing engine
├── supplier_verify.py   # Supplier price verification
├── requirements.txt     # Core dependencies
└── requirements-ui.txt  # Additional UI dependencies (FastAPI, PyWebView)
```

The UI is a plain HTML/CSS/JS single-page app — no build step, no framework. The FastAPI backend runs on `127.0.0.1` only and is never exposed to the network.

---

## Known limitations & next steps

This library is at the infrastructure stage. The logic has been manually verified against a handful of real HTS codes, but it has not been validated by a licensed customs broker or tested at scale. **Do not use duty estimates as the basis for binding financial or legal decisions without independent verification.**

### Before relying on this in production

- [ ] **Expand test coverage** — build a regression suite covering at least 30–50 real HTS codes across different rate types (free, ad valorem, specific/compound), countries (CN, KR, MX, BD, CA), and Chapter 99 overlays. The most dangerous failure mode is a rate parsing silently returning $0 duty and underestimating landed cost.
- [ ] **Have a licensed customs broker (CHB) review the duty calculation methodology** — particularly the Chapter 99 country scope logic and the handling of compound rates in `parse_rate()`. Chapter 99 is amended frequently and description wording can shift between HTS revisions, which affects the dynamic parser.
- [ ] **Add staleness detection for Chapter 99 rates** — per-code Ch.99 entries are cached in memory for the lifetime of the process. Add a check against `currentRelease` to warn users when tariff policy may have changed since the cache was populated.
- [ ] **Fix specific-rate handling in `supplier_verify.py`** — `verify()` currently uses ad valorem component only when computing effective duty rate. For goods with compound or specific rates (agricultural, steel, textiles by weight), this underreports.

### Known gap: USTR product-specific exclusions are not modeled

USTR has granted **thousands of product-specific exclusions** from Section 301 tariffs via Federal Register notices. These exclusions are **not encoded in the USITC HTS data** and cannot be retrieved from the `hts.usitc.gov` API. They are administered separately by CBP using USTR exclusion order numbers.

**What this means in practice:** An importer holding a valid USTR exclusion for their specific product will be quoted a higher duty than they actually owe. The tool will always overcharge on Section 301 goods in this scenario — it will never *under*charge, because exclusions only ever remove duty, they don't add it. This makes the error conservative (safe to use as a ceiling) but it means some landed cost calculations will be higher than reality.

**A complete solution requires one of:**
- Cross-referencing the [USTR exclusion search tool](https://ustr.gov/issue-areas/enforcement/section-301-investigations/search) (no public API; requires web scraping)
- Licensing a commercial trade data provider (Descartes, Flexport, Customs City) that maintains the exclusion database

This is tracked as a known limitation. Contributions welcome.

### If you find a bug

Please open an issue with the HTS code, origin country, and the rate string that parsed incorrectly. The more real-world cases get reported, the more reliable the rate parser becomes.

### Roadmap ideas

- Caching layer for HTS lookups to reduce API calls and handle USITC downtime
- Rate change diffing — detect when a tariff rate changes between HTS revisions
- Shopify / WooCommerce catalog sync
