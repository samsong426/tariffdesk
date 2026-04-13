"""
Catalog repricing tool for SMB importers.

Reads a product catalog (CSV or Excel), calculates the new landed cost for
every SKU using live USITC HTS tariff data, then produces a repriced catalog
showing exactly which products to adjust and by how much to hit a target margin.

Input columns (CSV/Excel):
  Required:
    sku              Unique product identifier
    hts_code         10-digit HTS code  e.g. 8712.00.25.00
    origin_country   ISO-2 country code  e.g. CN, VN, MX
    unit_cost_usd    FOB unit cost in USD

  Optional (fall back to CLI defaults if missing):
    product_name          Human-readable name (used in output only)
    current_price_usd     Current retail/wholesale price
    target_margin_pct     Override default target margin for this SKU
    freight_per_unit_usd  Pre-allocated freight cost per unit
    weight_kg             Unit weight in kg (needed for specific duty rates)
    quantity              Units in shipment (used with freight_total_usd default)

Output columns (adds to all input columns):
  landed_cost_usd       True all-in cost per unit
  base_duty_rate        Rate string from HTS (e.g. "5.5%")
  ch99_codes            Additional Chapter 99 duty codes (e.g. "9903.88.03")
  effective_duty_pct    Total duty as % of FOB cost
  current_margin_pct    Gross margin at current_price vs landed_cost
  required_price_usd    Price needed to hit target margin
  price_change_usd      required_price − current_price
  price_change_pct      % change required
  action                RAISE / MAINTAIN / LOWER  (relative to target margin)
  notes                 Warnings (e.g. "HTS not found", "rate unparseable")
"""

import csv
import sys
import json
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

MAX_WORKERS = 32  # cap to prevent resource exhaustion

from landed_cost import calculate, LandedCostResult, COUNTRY_NAMES


# ---------------------------------------------------------------------------
# Row model
# ---------------------------------------------------------------------------

class CatalogRow:
    """A single SKU row parsed from the input catalog."""

    REQUIRED = {"sku", "hts_code", "origin_country", "unit_cost_usd"}

    def __init__(self, raw: dict, defaults: "RepricingDefaults"):
        self.sku = str(raw["sku"]).strip()
        self.hts_code = str(raw["hts_code"]).strip()
        self.origin_country = str(raw["origin_country"]).strip().upper()
        self.unit_cost_usd = float(raw["unit_cost_usd"])

        self.product_name = str(raw.get("product_name") or "").strip() or self.sku
        self.current_price_usd = _opt_float(raw.get("current_price_usd"))
        self.target_margin_pct = _opt_float(raw.get("target_margin_pct")) or defaults.target_margin_pct
        self.freight_per_unit_usd = _opt_float(raw.get("freight_per_unit_usd")) or defaults.freight_per_unit_usd
        self.weight_kg = _opt_float(raw.get("weight_kg")) or 0.0
        self.quantity = _opt_float(raw.get("quantity")) or defaults.default_quantity
        self._raw = raw  # preserve all extra columns for pass-through

    def extra_fields(self) -> dict:
        """Any columns in the input not explicitly consumed above."""
        known = {"sku", "hts_code", "origin_country", "unit_cost_usd", "product_name",
                 "current_price_usd", "target_margin_pct", "freight_per_unit_usd",
                 "weight_kg", "quantity"}
        return {k: v for k, v in self._raw.items() if k not in known}


class RepricingDefaults:
    def __init__(
        self,
        target_margin_pct: float = 50.0,
        freight_per_unit_usd: float = 2.0,
        default_quantity: float = 100.0,
        insurance_rate_pct: float = 0.5,
        broker_fee_usd: float = 150.0,
        workers: int = 8,
    ):
        self.target_margin_pct = target_margin_pct
        self.freight_per_unit_usd = freight_per_unit_usd
        self.default_quantity = default_quantity
        self.insurance_rate_pct = insurance_rate_pct
        self.broker_fee_usd = broker_fee_usd
        self.workers = workers


# ---------------------------------------------------------------------------
# Pricing logic
# ---------------------------------------------------------------------------

def required_price(landed_cost: float, target_margin_pct: float) -> float:
    """
    Price needed to achieve target gross margin.
    Gross margin = (price − landed_cost) / price
    → price = landed_cost / (1 − margin%)
    """
    if target_margin_pct >= 100:
        raise ValueError("target_margin_pct must be < 100")
    return landed_cost / (1.0 - target_margin_pct / 100.0)


def current_margin(price: float, landed_cost: float) -> float:
    """Gross margin % at a given price."""
    if price <= 0:
        return 0.0
    return (price - landed_cost) / price * 100.0


# ---------------------------------------------------------------------------
# Result row
# ---------------------------------------------------------------------------

class RepricingResult:
    def __init__(self, row: CatalogRow, lc: Optional[LandedCostResult], error: str = ""):
        self.row = row
        self.lc = lc
        self.error = error

        if lc and not error:
            self.landed_cost = lc.unit_landed_cost
            self.base_duty_rate = lc.base_rate_raw
            self.ch99_codes = "; ".join(lc.ch99_codes)
            self.effective_duty_pct = round(lc.effective_duty_rate_pct, 2)
            self.req_price = required_price(lc.unit_landed_cost, row.target_margin_pct)

            if row.current_price_usd is not None:
                self.curr_margin = round(current_margin(row.current_price_usd, lc.unit_landed_cost), 2)
                self.price_change = self.req_price - row.current_price_usd
                self.price_change_pct = (self.price_change / row.current_price_usd * 100
                                         if row.current_price_usd else 0.0)
                if self.price_change > 0.005:
                    self.action = "RAISE"
                elif self.price_change < -0.005:
                    self.action = "LOWER"
                else:
                    self.action = "MAINTAIN"
            else:
                self.curr_margin = None
                self.price_change = None
                self.price_change_pct = None
                self.action = "—"
        else:
            self.landed_cost = None
            self.base_duty_rate = ""
            self.ch99_codes = ""
            self.effective_duty_pct = None
            self.req_price = None
            self.curr_margin = None
            self.price_change = None
            self.price_change_pct = None
            self.action = "ERROR"

    def to_dict(self) -> dict:
        r = self.row
        qty = int(r.quantity) if r.quantity == int(r.quantity) else r.quantity
        total_landed    = round(self.landed_cost * r.quantity, 2) if self.landed_cost is not None else None
        total_current   = round(r.current_price_usd * r.quantity, 2) if r.current_price_usd is not None else None
        total_required  = round(self.req_price * r.quantity, 2) if self.req_price is not None else None

        d = {
            "sku": r.sku,
            "product_name": r.product_name,
            "hts_code": r.hts_code,
            "origin_country": r.origin_country,
            "origin_name": COUNTRY_NAMES.get(r.origin_country, r.origin_country),
            "quantity": qty,
            "unit_cost_usd": _fmt(r.unit_cost_usd),
            "freight_per_unit_usd": _fmt(r.freight_per_unit_usd),
            "landed_cost_usd": _fmt(self.landed_cost),
            "base_duty_rate": self.base_duty_rate,
            "ch99_codes": self.ch99_codes,
            "effective_duty_pct": _fmt(self.effective_duty_pct),
            "target_margin_pct": _fmt(r.target_margin_pct),
            "current_price_usd": _fmt(r.current_price_usd),
            "current_margin_pct": _fmt(self.curr_margin),
            "required_price_usd": _fmt(self.req_price, decimals=2),
            "price_change_usd": _fmt(self.price_change, decimals=2),
            "price_change_pct": _fmt(self.price_change_pct, decimals=1),
            "total_landed_cost": _fmt(total_landed, decimals=2),
            "total_current_revenue": _fmt(total_current, decimals=2),
            "total_required_revenue": _fmt(total_required, decimals=2),
            "action": self.action,
            "notes": self.error,
        }
        d.update(r.extra_fields())
        return d


# ---------------------------------------------------------------------------
# Batch processor
# ---------------------------------------------------------------------------

def reprice_catalog(
    rows: list[CatalogRow],
    defaults: RepricingDefaults,
    progress_cb=None,
) -> list[RepricingResult]:
    """
    Calculate landed cost for every row in parallel and return results
    in the same order as the input.
    """
    results: dict[int, RepricingResult] = {}

    def process(idx: int, row: CatalogRow) -> tuple[int, RepricingResult]:
        try:
            lc = calculate(
                hts_code=row.hts_code,
                unit_cost_usd=row.unit_cost_usd,
                quantity=row.quantity,
                origin_country=row.origin_country,
                freight_total_usd=row.freight_per_unit_usd * row.quantity,
                weight_kg_per_unit=row.weight_kg,
                insurance_rate_pct=defaults.insurance_rate_pct,
                broker_fee_usd=defaults.broker_fee_usd,
            )
            return idx, RepricingResult(row, lc)
        except Exception as e:
            return idx, RepricingResult(row, None, error=str(e))

    with ThreadPoolExecutor(max_workers=defaults.workers) as pool:
        futures = {pool.submit(process, i, row): i for i, row in enumerate(rows)}
        for fut in as_completed(futures):
            idx, result = fut.result()
            results[idx] = result
            if progress_cb:
                progress_cb(len(results), len(rows))

    return [results[i] for i in range(len(rows))]


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------

def _opt_float(v) -> Optional[float]:
    if v is None or str(v).strip() == "":
        return None
    try:
        return float(str(v).replace(",", "").replace("$", "").strip())
    except (ValueError, TypeError):
        return None


def _fmt(v, decimals: int = 4) -> str:
    if v is None:
        return ""
    return f"{v:.{decimals}f}"


# Characters that Excel/Google Sheets interpret as formula prefixes
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

def _safe_cell(value) -> str:
    """Prevent CSV/Excel formula injection by prefixing dangerous values with a tab."""
    s = str(value) if value is not None else ""
    if s.startswith(_FORMULA_PREFIXES):
        return "\t" + s
    return s


def read_catalog(path: str | Path, defaults: RepricingDefaults) -> list[CatalogRow]:
    """Read CSV or Excel (.xlsx) catalog file into CatalogRow list."""
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xls"):
        rows = _read_excel(p)
    else:
        rows = _read_csv(p)

    missing = CatalogRow.REQUIRED - set(rows[0].keys() if rows else [])
    if missing:
        raise ValueError(f"Catalog missing required columns: {', '.join(sorted(missing))}")

    return [CatalogRow(r, defaults) for r in rows]


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _read_excel(path: Path) -> list[dict]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h).strip().lower().replace(" ", "_") if h else f"col_{i}"
               for i, h in enumerate(rows[0])]
    return [dict(zip(headers, row)) for row in rows[1:] if any(c is not None for c in row)]


def write_csv(results: list[RepricingResult], path: str | Path):
    p = Path(path)
    if not results:
        return
    rows = [r.to_dict() for r in results]
    with open(p, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def write_excel(results: list[RepricingResult], path: str | Path):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    p = Path(path)
    rows = [r.to_dict() for r in results]
    if not rows:
        return

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Repriced Catalog"

    headers = list(rows[0].keys())

    # Header style
    header_fill = PatternFill("solid", fgColor="1F3864")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
        cell.border = border

    # Action colours
    action_fills = {
        "RAISE":    PatternFill("solid", fgColor="FFE0E0"),  # light red
        "LOWER":    PatternFill("solid", fgColor="E0F0E0"),  # light green
        "MAINTAIN": PatternFill("solid", fgColor="F5F5F5"),  # grey
        "ERROR":    PatternFill("solid", fgColor="FFF3CD"),  # yellow
    }

    for row_idx, row_data in enumerate(rows, 2):
        action = row_data.get("action", "")
        row_fill = action_fills.get(action)
        for col_idx, key in enumerate(headers, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=_safe_cell(row_data[key]))
            cell.border = border
            cell.font = Font(size=10)
            if key == "action":
                cell.fill = action_fills.get(action, PatternFill())
                cell.font = Font(size=10, bold=True)
            elif row_fill and action in ("RAISE", "LOWER"):
                cell.fill = row_fill

    # Auto-width columns
    for col_idx, header in enumerate(headers, 1):
        col_values = [str(rows[r].get(header, "")) for r in range(len(rows))]
        max_len = max(len(header), max((len(v) for v in col_values), default=0))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 3, 30)

    # Freeze header row
    ws.freeze_panes = "A2"

    # Summary sheet
    ws2 = wb.create_sheet("Summary")
    _write_summary(ws2, results)

    wb.save(p)


def _write_summary(ws, results: list[RepricingResult]):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment

    actionable = [r for r in results if r.lc is not None]
    errors = [r for r in results if r.error]
    raises = [r for r in actionable if r.action == "RAISE"]
    lowers = [r for r in actionable if r.action == "LOWER"]
    maintains = [r for r in actionable if r.action == "MAINTAIN"]

    total_current = sum(
        r.row.current_price_usd * r.row.quantity for r in actionable
        if r.row.current_price_usd is not None
    )
    total_required = sum(
        r.req_price * r.row.quantity for r in actionable
        if r.req_price is not None
    )

    avg_eff_duty = (
        sum(r.effective_duty_pct for r in actionable if r.effective_duty_pct is not None)
        / len(actionable) if actionable else 0
    )

    summary_data = [
        ("TARIFFDESK — Catalog Repricing Summary", ""),
        ("", ""),
        ("Total SKUs processed", len(results)),
        ("Successfully priced", len(actionable)),
        ("Errors / skipped", len(errors)),
        ("", ""),
        ("RAISE  (price increase needed)", len(raises)),
        ("LOWER  (above-target margin)", len(lowers)),
        ("MAINTAIN  (at target)", len(maintains)),
        ("", ""),
        ("Avg effective duty rate", f"{avg_eff_duty:.1f}%"),
        ("", ""),
        ("Total current revenue (if all sold)", f"${total_current:,.2f}"),
        ("Total required revenue (at target margin)", f"${total_required:,.2f}"),
        ("Revenue gap", f"${total_required - total_current:,.2f}"),
    ]

    for row_idx, (label, value) in enumerate(summary_data, 1):
        ws.cell(row=row_idx, column=1, value=label).font = Font(
            bold=(row_idx == 1 or label.startswith(("RAISE", "LOWER", "MAINTAIN", "Total", "Avg", "Revenue", "Error"))),
            size=11 if row_idx == 1 else 10,
        )
        ws.cell(row=row_idx, column=2, value=value)

    ws.column_dimensions["A"].width = 42
    ws.column_dimensions["B"].width = 20


# ---------------------------------------------------------------------------
# Summary to stdout
# ---------------------------------------------------------------------------

def print_summary(results: list[RepricingResult]):
    actionable = [r for r in results if r.lc is not None]
    errors = [r for r in results if r.error]
    raises = [r for r in actionable if r.action == "RAISE"]
    lowers = [r for r in actionable if r.action == "LOWER"]

    print(f"\n{'═'*72}")
    print(f"  TARIFFDESK CATALOG REPRICING  —  {len(results)} SKUs processed")
    print(f"{'═'*72}")
    print(f"  ✓  Priced:    {len(actionable):>4}    Errors: {len(errors)}")
    print(f"  ↑  RAISE:     {len(raises):>4}    prices need to go up")
    print(f"  ↓  LOWER:     {len(lowers):>4}    already above target margin")
    print(f"{'─'*72}")

    if raises:
        print(f"\n  Top price increases needed:\n")
        print(f"  {'SKU':<18} {'Product':<28} {'Country':<6} {'Curr $':>8} {'Req $':>8} {'Chg %':>7} {'Eff Duty':>9}")
        print(f"  {'─'*18} {'─'*28} {'─'*6} {'─'*8} {'─'*8} {'─'*7} {'─'*9}")
        top = sorted(raises, key=lambda r: (r.price_change_pct or 0), reverse=True)[:15]
        for r in top:
            curr = f"${r.row.current_price_usd:.2f}" if r.row.current_price_usd else "  —"
            req  = f"${r.req_price:.2f}" if r.req_price else "  —"
            chg  = f"{r.price_change_pct:+.1f}%" if r.price_change_pct is not None else "  —"
            duty = f"{r.effective_duty_pct:.1f}%" if r.effective_duty_pct is not None else "  —"
            print(f"  {r.row.sku:<18} {r.row.product_name[:27]:<28} {r.row.origin_country:<6} {curr:>8} {req:>8} {chg:>7} {duty:>9}")

    if errors:
        print(f"\n  Errors:\n")
        for r in errors[:10]:
            print(f"  {r.row.sku:<18} {r.error}")

    print(f"\n{'═'*72}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli():
    parser = argparse.ArgumentParser(
        description="Reprice an import catalog using live HTS tariff data",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python catalog_reprice.py catalog.csv --margin 50 --out repriced.xlsx
  python catalog_reprice.py catalog.xlsx --margin 45 --freight 3.00 --out repriced.csv
  python catalog_reprice.py catalog.csv --margin 50 --summary-only
  python catalog_reprice.py --sample > sample_catalog.csv
        """,
    )
    parser.add_argument("input", nargs="?", help="Input catalog file (CSV or XLSX)")
    parser.add_argument("--margin", type=float, default=50.0,
                        help="Default target gross margin %% (default: 50)")
    parser.add_argument("--freight", type=float, default=2.0,
                        help="Default freight cost per unit USD (default: 2.00)")
    parser.add_argument("--quantity", type=float, default=100.0,
                        help="Default shipment quantity per SKU (default: 100)")
    parser.add_argument("--broker", type=float, default=150.0,
                        help="Customs broker flat fee USD (default: 150)")
    parser.add_argument("--insurance", type=float, default=0.5,
                        help="Cargo insurance %% of cargo value (default: 0.5)")
    parser.add_argument("--workers", type=int, default=8,
                        help=f"Parallel workers for HTS lookups (default: 8, max: {MAX_WORKERS})")
    parser.add_argument("--out", help="Output file path (CSV or XLSX). Default: <input>_repriced.xlsx")
    parser.add_argument("--summary-only", action="store_true",
                        help="Print summary to stdout, skip file output")
    parser.add_argument("--json", action="store_true",
                        help="Output results as JSON to stdout")
    parser.add_argument("--sample", action="store_true",
                        help="Print a sample catalog CSV and exit")

    args = parser.parse_args()

    if args.sample:
        _print_sample_csv()
        return

    if not args.input:
        parser.error("input file is required (or use --sample)")

    defaults = RepricingDefaults(
        target_margin_pct=args.margin,
        freight_per_unit_usd=args.freight,
        default_quantity=args.quantity,
        broker_fee_usd=args.broker,
        insurance_rate_pct=args.insurance,
        workers=min(args.workers, MAX_WORKERS),
    )

    try:
        print(f"Reading catalog: {args.input}", file=sys.stderr)
        rows = read_catalog(args.input, defaults)
    except FileNotFoundError:
        print(f"Error: file not found: {args.input}", file=sys.stderr)
        sys.exit(1)
    except (ValueError, OSError) as e:
        print(f"Error reading catalog: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"Processing {len(rows)} SKUs…", file=sys.stderr)

    done = [0]
    def progress(n, total):
        done[0] = n
        print(f"\r  {n}/{total}", end="", flush=True, file=sys.stderr)

    results = reprice_catalog(rows, defaults, progress_cb=progress)
    print("", file=sys.stderr)

    if args.json:
        print(json.dumps([r.to_dict() for r in results], indent=2))
        return

    print_summary(results)

    if not args.summary_only:
        out_path = args.out
        if not out_path:
            stem = Path(args.input).stem
            out_path = str(Path(args.input).parent / f"{stem}_repriced.xlsx")

        ext = Path(out_path).suffix.lower()
        if ext in (".xlsx", ".xls"):
            write_excel(results, out_path)
        else:
            write_csv(results, out_path)
        print(f"Output written to: {out_path}")


def _print_sample_csv():
    # HTS codes verified against 2026 USITC HTS Revision 5
    sample = """\
sku,product_name,hts_code,origin_country,unit_cost_usd,current_price_usd,target_margin_pct,freight_per_unit_usd,weight_kg,quantity
SKU-001,Road Bicycle (light),8712.00.25.00,CN,45.00,89.99,,2.50,8.5,200
SKU-002,Mountain Bicycle,8712.00.48.00,TW,85.00,179.99,,3.00,12.0,100
SKU-003,Bicycle Helmet (safety),6506.10.30,CN,12.00,34.99,55,,0.4,500
SKU-004,Men's Cotton T-Shirt,6109.10.00.12,BD,8.50,24.99,,0.80,0.25,1000
SKU-005,Women's Cotton T-Shirt,6109.10.00.12,VN,9.00,24.99,60,0.80,0.25,800
SKU-006,Rubber Bicycle Tire,4011.50.00.00,CN,6.50,18.99,,0.50,1.2,600
SKU-007,Bicycle Chain,7315.11.00.10,CN,4.20,12.99,,0.30,0.6,1000
SKU-008,Cotton Hoodie,6110.20.20.10,CN,15.00,49.99,,1.20,0.7,400
SKU-009,Stainless Steel Tumbler,7323.93.00,CN,7.80,24.99,,0.60,0.5,500
SKU-010,Wireless Earbuds,8518.30.20.00,CN,18.00,59.99,60,1.00,0.2,300
SKU-011,Foam Floor Mat,4016.91.00.00,VN,9.50,29.99,,1.50,1.5,400
SKU-012,LED Lamp (household),9405.21.40,CN,14.00,39.99,,1.20,1.0,600
"""
    print(sample.strip())


if __name__ == "__main__":
    _cli()
