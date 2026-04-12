"""
Supplier cost verification tool.

Answers the question: "My supplier raised their price and blamed tariffs —
is that increase actually justified by the tariff, or are they padding?"

The tariff is paid by the US importer, not the foreign supplier.  A supplier
can legitimately pass through tariff costs only if THEIR inputs are subject to
US tariffs (rare).  Most of the time, a supplier invoking "tariffs" to raise
their FOB price is opportunistic.

This tool:
  1. Fetches the actual current tariff rate for the HTS code / origin country
  2. Computes what landed cost SHOULD be if only the tariff changed
  3. Compares against what the supplier is actually quoting
  4. Quantifies the "padding" — the overcharge above and beyond the tariff

Usage patterns
--------------
  # Supplier raised FOB price; you know old vs new FOB
  python supplier_verify.py verify \
      --hts 8712.00.25.00 --origin CN \
      --old-fob 45 --new-fob 58 --freight 2.50

  # You only know old and new total landed cost (freight already baked in)
  python supplier_verify.py verify \
      --hts 8712.00.25.00 --origin CN \
      --old-landed 47.50 --new-fob 58 --freight 2.50

  # Supplier claims tariff was cancelled on their product — verify
  python supplier_verify.py verify \
      --hts 6109.10.00.12 --origin VN \
      --old-fob 9.00 --new-fob 11.50 --freight 0.80

  # Batch verify a CSV of supplier quotes
  python supplier_verify.py batch supplier_quotes.csv --out verification.xlsx
"""

import csv
import json
import sys
import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

MAX_WORKERS = 32  # cap to prevent resource exhaustion

# Characters that Excel/Google Sheets interpret as formula prefixes
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

def _safe_cell(value) -> str:
    """Prevent CSV/Excel formula injection by prefixing dangerous values with a tab."""
    s = str(value) if value is not None else ""
    if s.startswith(_FORMULA_PREFIXES):
        return "\t" + s
    return s

from dataclasses import replace as dc_replace
from landed_cost import (
    calculate, LandedCostResult, COUNTRY_NAMES,
    parse_rate, get_ch99_adder, extract_ch99_codes, _ch99_applies_to,
    FTA_CODES, COLUMN_2_COUNTRIES, extract_fta_rate,
)
from hts_client import lookup, get_rates, _strip_html


# ---------------------------------------------------------------------------
# Core verification logic
# ---------------------------------------------------------------------------

@dataclass
class VerificationResult:
    # Product info
    hts_code: str
    description: str
    origin_country: str
    origin_name: str

    # Rates
    base_rate_raw: str
    ch99_codes: list[str]
    ch99_rate_raw: str
    effective_duty_pct: float        # total duty as % of FOB

    # Baseline (before tariff / before supplier price change)
    old_fob: float                   # what you were paying
    old_tariff_pct: float            # tariff rate that was in effect then (default 0)
    old_tariff_cost: float
    old_landed: float                # old_fob + old_tariff_cost + freight

    # What SHOULD happen if only the tariff changed (FOB stays at old_fob)
    justified_fob: float             # = old_fob  (no FOB increase is justified)
    justified_tariff_cost: float     # old_fob * new effective_duty_pct
    justified_landed: float          # justified_fob + justified_tariff_cost + freight

    # What the supplier is actually quoting
    new_fob: float
    new_tariff_cost: float           # new_fob * effective_duty_pct
    new_landed: float                # new_fob + new_tariff_cost + freight

    # Freight / other costs (same both scenarios)
    freight_per_unit: float
    broker_per_unit: float
    insurance_per_unit: float

    @property
    def fob_increase(self) -> float:
        return self.new_fob - self.old_fob

    @property
    def fob_increase_pct(self) -> float:
        return (self.fob_increase / self.old_fob * 100) if self.old_fob else 0.0

    @property
    def tariff_justified_increase(self) -> float:
        """The landed cost increase that is purely attributable to the tariff."""
        return self.justified_tariff_cost - self.old_tariff_cost

    @property
    def supplier_padding(self) -> float:
        """
        How much MORE the new landed cost is vs the tariff-justified landed cost.
        Positive = supplier is overcharging beyond what the tariff requires.
        Negative = supplier is absorbing some of the tariff (discounting).
        """
        return self.new_landed - self.justified_landed

    @property
    def supplier_padding_pct(self) -> float:
        """Padding as % of the justified landed cost."""
        return (self.supplier_padding / self.justified_landed * 100) if self.justified_landed else 0.0

    @property
    def total_cost_increase(self) -> float:
        return self.new_landed - self.old_landed

    @property
    def total_cost_increase_pct(self) -> float:
        return (self.total_cost_increase / self.old_landed * 100) if self.old_landed else 0.0

    @property
    def verdict(self) -> str:
        if self.effective_duty_pct == 0:
            if self.fob_increase > 0.01:
                return "NO_TARIFF_APPLIES"   # supplier cited tariff but there isn't one
            return "CLEAN"
        if self.supplier_padding <= 0.01:
            return "JUSTIFIED"
        if self.supplier_padding_pct <= 5:
            return "MINOR_PADDING"           # ≤5% above justified — rounding / currency
        if self.supplier_padding_pct <= 20:
            return "MODERATE_PADDING"
        return "EXCESSIVE_PADDING"

    @property
    def verdict_label(self) -> str:
        return {
            "CLEAN":             "✓  Clean — no tariff, no price change",
            "NO_TARIFF_APPLIES": "✗  No tariff on this product/origin — increase unjustified",
            "JUSTIFIED":         "✓  Increase is fully explained by the tariff",
            "MINOR_PADDING":     "~  Minor padding (≤5% above justified) — likely rounding",
            "MODERATE_PADDING":  "!  Moderate overcharge beyond the tariff",
            "EXCESSIVE_PADDING": "✗  Excessive overcharge — negotiate or find new supplier",
        }[self.verdict]

    def display(self) -> str:
        w = 66
        sep = "─" * w

        lines = [
            f"{'═'*w}",
            f"  SUPPLIER COST VERIFICATION",
            f"  HTS {self.hts_code}  ·  {self.description[:50]}",
            f"  Origin: {self.origin_name} ({self.origin_country})",
            f"{'═'*w}",
            f"",
            f"  Current tariff rate",
            f"  {'Base rate:':<30} {self.base_rate_raw or 'Free'}",
        ]

        if self.ch99_codes:
            lines.append(f"  {'Section 301 / Ch.99:':<30} {self.ch99_rate_raw}  ({', '.join(self.ch99_codes)})")

        lines += [
            f"  {'Effective duty rate:':<30} {self.effective_duty_pct:.1f}%",
            f"",
            sep,
            f"  {'':30} {'Old':>10}  {'Justified':>10}  {'Quoted':>10}",
            sep,
            f"  {'FOB unit price':<30} ${self.old_fob:>8.2f}  ${self.justified_fob:>8.2f}  ${self.new_fob:>8.2f}",
            f"  {'Tariff cost':<30} ${self.old_tariff_cost:>8.2f}  ${self.justified_tariff_cost:>8.2f}  ${self.new_tariff_cost:>8.2f}",
            f"  {'Freight':<30} ${self.freight_per_unit:>8.2f}  ${self.freight_per_unit:>8.2f}  ${self.freight_per_unit:>8.2f}",
        ]

        if self.insurance_per_unit or self.broker_per_unit:
            other = self.insurance_per_unit + self.broker_per_unit
            lines.append(f"  {'Insurance + broker':<30} ${other:>8.2f}  ${other:>8.2f}  ${other:>8.2f}")

        lines += [
            sep,
            f"  {'LANDED COST / UNIT':<30} ${self.old_landed:>8.2f}  ${self.justified_landed:>8.2f}  ${self.new_landed:>8.2f}",
            f"",
            f"{'═'*w}",
            f"  VERDICT:  {self.verdict_label}",
            f"{'═'*w}",
            f"",
        ]

        # Breakdown of the increase
        lines.append(f"  Cost increase breakdown (vs old landed ${self.old_landed:.2f}/unit):")
        lines.append(f"")
        lines.append(f"  {'Tariff-justified increase:':<38} +${self.tariff_justified_increase:.2f}/unit")

        if abs(self.supplier_padding) >= 0.01:
            sign = "+" if self.supplier_padding >= 0 else "-"
            label = "Supplier padding (overcharge):" if self.supplier_padding > 0 else "Supplier subsidy (absorbing tariff):"
            lines.append(f"  {label:<38}  {sign}${abs(self.supplier_padding):.2f}/unit  ({self.supplier_padding_pct:+.1f}%)")

        lines += [
            f"  {'Total cost increase:':<38} +${self.total_cost_increase:.2f}/unit  ({self.total_cost_increase_pct:+.1f}%)",
            f"",
        ]

        if self.supplier_padding > 0.01:
            lines.append(
                f"  At 500 units, padding costs you an extra  ${self.supplier_padding * 500:,.0f}"
            )
            lines.append(
                f"  Negotiating FOB back to ${self.old_fob:.2f} would save  ${self.fob_increase * 500:,.0f}"
            )

        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "hts_code": self.hts_code,
            "description": self.description,
            "origin_country": self.origin_country,
            "origin_name": self.origin_name,
            "base_rate_raw": self.base_rate_raw,
            "ch99_codes": "; ".join(self.ch99_codes),
            "effective_duty_pct": round(self.effective_duty_pct, 2),
            "old_fob": self.old_fob,
            "old_tariff_pct": self.old_tariff_pct,
            "old_landed": round(self.old_landed, 4),
            "justified_landed": round(self.justified_landed, 4),
            "new_fob": self.new_fob,
            "new_landed": round(self.new_landed, 4),
            "fob_increase": round(self.fob_increase, 4),
            "fob_increase_pct": round(self.fob_increase_pct, 2),
            "tariff_justified_increase": round(self.tariff_justified_increase, 4),
            "supplier_padding": round(self.supplier_padding, 4),
            "supplier_padding_pct": round(self.supplier_padding_pct, 2),
            "total_cost_increase_pct": round(self.total_cost_increase_pct, 2),
            "verdict": self.verdict,
        }


# ---------------------------------------------------------------------------
# Calculator
# ---------------------------------------------------------------------------

def verify(
    hts_code: str,
    old_fob: float,
    new_fob: float,
    origin_country: str = "CN",
    old_tariff_pct: float = 0.0,
    freight_per_unit: float = 0.0,
    weight_kg: float = 0.0,
    quantity: float = 100.0,
    insurance_rate_pct: float = 0.5,
    broker_fee_usd: float = 150.0,
) -> VerificationResult:
    """
    Verify whether a supplier's price increase is justified by tariff changes.

    Args:
        hts_code:          HTS code (8 or 10-digit)
        old_fob:           What you were paying the supplier before (FOB USD/unit)
        new_fob:           What the supplier is now quoting (FOB USD/unit)
        origin_country:    ISO-2 origin country
        old_tariff_pct:    Effective duty rate that was in effect previously (default 0)
                           Use 0 if the tariff is new; use the old rate if it changed
        freight_per_unit:  Freight cost per unit USD (same both scenarios)
        weight_kg:         Unit weight in kg
        quantity:          Shipment size (for broker fee allocation)
        insurance_rate_pct: Cargo insurance % of cargo value
        broker_fee_usd:    Flat broker fee per shipment
    """
    country = origin_country.upper()

    # --- Fetch current tariff via the same logic as landed_cost.calculate() ---
    context = get_rates(hts_code)
    entry = next((e for e in context if e.hts_code == hts_code), None)
    if entry is None:
        # prefix fallback
        clean = hts_code.replace(".", "")
        best, best_len = None, 0
        for e in context:
            ec = e.hts_code.replace(".", "")
            if clean.startswith(ec) and len(ec) > best_len:
                best, best_len = e, len(ec)
        entry = best
    if entry is None:
        raise ValueError(f"HTS code not found: {hts_code}")

    # Inherit parent rates when leaf node is blank
    if not entry.general_rate and not entry.footnotes:
        for candidate in reversed(context[:context.index(entry)]):
            if candidate.general_rate or candidate.footnotes:
                entry = dc_replace(
                    entry,
                    general_rate=candidate.general_rate,
                    special_rate=candidate.special_rate or entry.special_rate,
                    other_rate=candidate.other_rate or entry.other_rate,
                    footnotes=candidate.footnotes or entry.footnotes,
                )
                break

    use_column_2 = country in COLUMN_2_COUNTRIES
    fta_code = FTA_CODES.get(country)

    if use_column_2:
        base_rate_str = entry.other_rate
    elif fta_code and entry.special_rate:
        fta_str = extract_fta_rate(entry.special_rate, fta_code)
        base_rate_str = fta_str if fta_str is not None else entry.general_rate
    else:
        base_rate_str = entry.general_rate

    from landed_cost import parse_rate as _parse_rate
    base_parsed = _parse_rate(base_rate_str)
    base_duty_pct = base_parsed.ad_valorem_pct  # for now ad-valorem only in effective rate

    fn_columns = ["other"] if use_column_2 else ["general"]
    all_ch99 = extract_ch99_codes(entry.footnotes, columns=fn_columns)
    ch99_codes = [c for c in all_ch99 if _ch99_applies_to(c, country)]

    ch99_pct_total = 0.0
    ch99_parts: list[str] = []
    for code in ch99_codes:
        adder = get_ch99_adder(code)
        if not adder.is_free and not adder.unparseable and adder.ad_valorem_pct:
            ch99_pct_total += adder.ad_valorem_pct
            ch99_parts.append(f"+{adder.ad_valorem_pct:.4g}%")

    effective_duty_pct = base_duty_pct + ch99_pct_total
    ch99_rate_raw = " ".join(ch99_parts)

    # --- Other per-unit costs (same for all scenarios) ---
    broker_per_unit = broker_fee_usd / quantity if quantity else 0
    cargo_value = old_fob * quantity
    insurance_per_unit = (insurance_rate_pct / 100) * cargo_value / quantity if quantity else 0
    other = freight_per_unit + broker_per_unit + insurance_per_unit

    # --- Three scenarios ---
    old_tariff_cost = (old_tariff_pct / 100) * old_fob
    old_landed = old_fob + old_tariff_cost + other

    justified_tariff_cost = (effective_duty_pct / 100) * old_fob
    justified_landed = old_fob + justified_tariff_cost + other

    new_tariff_cost = (effective_duty_pct / 100) * new_fob
    new_landed = new_fob + new_tariff_cost + other

    return VerificationResult(
        hts_code=hts_code,
        description=entry.description,
        origin_country=country,
        origin_name=COUNTRY_NAMES.get(country, country),
        base_rate_raw=base_rate_str,
        ch99_codes=ch99_codes,
        ch99_rate_raw=ch99_rate_raw,
        effective_duty_pct=effective_duty_pct,
        old_fob=old_fob,
        old_tariff_pct=old_tariff_pct,
        old_tariff_cost=old_tariff_cost,
        old_landed=old_landed,
        justified_fob=old_fob,
        justified_tariff_cost=justified_tariff_cost,
        justified_landed=justified_landed,
        new_fob=new_fob,
        new_tariff_cost=new_tariff_cost,
        new_landed=new_landed,
        freight_per_unit=freight_per_unit,
        broker_per_unit=broker_per_unit,
        insurance_per_unit=insurance_per_unit,
    )


# ---------------------------------------------------------------------------
# Batch mode
# ---------------------------------------------------------------------------

def verify_batch(
    rows: list[dict],
    freight_default: float = 2.0,
    quantity_default: float = 100.0,
    broker_fee_usd: float = 150.0,
    workers: int = 8,
    progress_cb=None,
) -> list[dict]:
    """
    Verify a list of supplier quote rows in parallel.

    Each row dict must have: hts_code, origin_country, old_fob, new_fob
    Optional: freight_per_unit, weight_kg, quantity, old_tariff_pct, sku, supplier, product_name
    """
    results: dict[int, dict] = {}

    def process(idx: int, row: dict) -> tuple[int, dict]:
        base = {
            "sku": row.get("sku", f"row-{idx+1}"),
            "supplier": row.get("supplier", ""),
            "product_name": row.get("product_name", ""),
        }
        try:
            r = verify(
                hts_code=str(row["hts_code"]).strip(),
                old_fob=float(row["old_fob"]),
                new_fob=float(row["new_fob"]),
                origin_country=str(row.get("origin_country", "CN")).strip(),
                old_tariff_pct=float(row.get("old_tariff_pct") or 0),
                freight_per_unit=float(row.get("freight_per_unit") or freight_default),
                weight_kg=float(row.get("weight_kg") or 0),
                quantity=float(row.get("quantity") or quantity_default),
                broker_fee_usd=broker_fee_usd,
            )
            return idx, {**base, **r.to_dict(), "error": ""}
        except Exception as e:
            return idx, {**base,
                "hts_code": row.get("hts_code", ""),
                "origin_country": row.get("origin_country", ""),
                "old_fob": row.get("old_fob", ""),
                "new_fob": row.get("new_fob", ""),
                "verdict": "ERROR",
                "error": str(e)}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(process, i, row): i for i, row in enumerate(rows)}
        for fut in as_completed(futures):
            idx, result = fut.result()
            results[idx] = result
            if progress_cb:
                progress_cb(len(results), len(rows))

    return [results[i] for i in range(len(rows))]


# ---------------------------------------------------------------------------
# I/O
# ---------------------------------------------------------------------------

def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_results_csv(rows: list[dict], path: Path):
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def write_results_excel(rows: list[dict], path: Path):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    if not rows:
        return

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Verification Results"

    headers = list(rows[0].keys())
    header_fill = PatternFill("solid", fgColor="1F3864")
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for ci, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=ci, value=h)
        cell.fill = header_fill
        cell.font = Font(bold=True, color="FFFFFF", size=10)
        cell.alignment = Alignment(horizontal="center")
        cell.border = border

    verdict_fills = {
        "JUSTIFIED":         PatternFill("solid", fgColor="E0F0E0"),
        "CLEAN":             PatternFill("solid", fgColor="F0F0F0"),
        "MINOR_PADDING":     PatternFill("solid", fgColor="FFFDE7"),
        "MODERATE_PADDING":  PatternFill("solid", fgColor="FFE0B2"),
        "EXCESSIVE_PADDING": PatternFill("solid", fgColor="FFE0E0"),
        "NO_TARIFF_APPLIES": PatternFill("solid", fgColor="FFD0D0"),
        "ERROR":             PatternFill("solid", fgColor="FFF3CD"),
    }

    for ri, row_data in enumerate(rows, 2):
        verdict = row_data.get("verdict", "")
        vfill = verdict_fills.get(verdict)
        for ci, key in enumerate(headers, 1):
            cell = ws.cell(row=ri, column=ci, value=_safe_cell(row_data.get(key, "")))
            cell.border = border
            cell.font = Font(size=10, bold=(key == "verdict"))
            if key == "verdict" and vfill:
                cell.fill = vfill

    for ci, h in enumerate(headers, 1):
        vals = [str(rows[r].get(h, "")) for r in range(len(rows))]
        ws.column_dimensions[get_column_letter(ci)].width = min(max(len(h), max((len(v) for v in vals), default=0)) + 3, 32)

    ws.freeze_panes = "A2"

    # Summary
    ws2 = wb.create_sheet("Summary")
    _write_batch_summary(ws2, rows)

    wb.save(path)


def _write_batch_summary(ws, rows: list[dict]):
    from openpyxl.styles import Font

    counts = {}
    total_padding = 0.0
    for r in rows:
        v = r.get("verdict", "ERROR")
        counts[v] = counts.get(v, 0) + 1
        p = r.get("supplier_padding")
        if p and isinstance(p, (int, float)):
            total_padding += p

    data = [
        ("TARIFFDESK — Supplier Verification Summary", ""),
        ("", ""),
        ("Total quotes analyzed", len(rows)),
        ("", ""),
        ("✓  JUSTIFIED / CLEAN", counts.get("JUSTIFIED", 0) + counts.get("CLEAN", 0)),
        ("~  MINOR PADDING", counts.get("MINOR_PADDING", 0)),
        ("!  MODERATE PADDING", counts.get("MODERATE_PADDING", 0)),
        ("✗  EXCESSIVE PADDING", counts.get("EXCESSIVE_PADDING", 0)),
        ("✗  NO TARIFF APPLIES", counts.get("NO_TARIFF_APPLIES", 0)),
        ("   ERRORS", counts.get("ERROR", 0)),
        ("", ""),
        ("Total supplier padding across all rows", f"${total_padding:,.2f}/unit"),
    ]
    for ri, (label, value) in enumerate(data, 1):
        ws.cell(row=ri, column=1, value=label).font = Font(bold=(ri == 1), size=10)
        ws.cell(row=ri, column=2, value=value)
    ws.column_dimensions["A"].width = 44
    ws.column_dimensions["B"].width = 20


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli():
    parser = argparse.ArgumentParser(
        description="Verify whether a supplier price increase is tariff-justified",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Single quote — bicycle, China, FOB went from $45 to $58
  python supplier_verify.py verify --hts 8712.00.25.00 --origin CN \\
      --old-fob 45 --new-fob 58 --freight 2.50

  # Tariff CHANGED (was 5%, now higher) — provide old rate
  python supplier_verify.py verify --hts 6109.10.00.12 --origin CN \\
      --old-fob 8.50 --new-fob 10.00 --old-tariff 5 --freight 0.80

  # Batch verify a CSV
  python supplier_verify.py batch quotes.csv --out verification.xlsx

  # Generate a sample batch CSV
  python supplier_verify.py --sample > supplier_quotes.csv
        """,
    )
    parser.add_argument("--sample", action="store_true", help="Print sample batch CSV and exit")
    sub = parser.add_subparsers(dest="cmd")

    pv = sub.add_parser("verify", help="Verify a single supplier quote")
    pv.add_argument("--hts", required=True, help="HTS code")
    pv.add_argument("--origin", default="CN", help="ISO-2 origin country (default: CN)")
    pv.add_argument("--old-fob", type=float, required=True,
                    help="FOB price you were paying before (USD/unit)")
    pv.add_argument("--new-fob", type=float, required=True,
                    help="Supplier's new quoted FOB price (USD/unit)")
    pv.add_argument("--old-tariff", type=float, default=0.0,
                    help="Effective duty rate that was in effect before (default: 0)")
    pv.add_argument("--freight", type=float, default=2.0,
                    help="Freight cost per unit USD (default: 2.00)")
    pv.add_argument("--qty", type=float, default=100.0,
                    help="Shipment quantity (for broker fee split, default: 100)")
    pv.add_argument("--json", action="store_true")

    pb = sub.add_parser("batch", help="Verify multiple quotes from a CSV file")
    pb.add_argument("input", help="CSV with columns: hts_code, origin_country, old_fob, new_fob")
    pb.add_argument("--freight", type=float, default=2.0)
    pb.add_argument("--qty", type=float, default=100.0)
    pb.add_argument("--broker", type=float, default=150.0)
    pb.add_argument("--workers", type=int, default=8,
                    help=f"Parallel workers (default: 8, max: {MAX_WORKERS})")
    pb.add_argument("--out", help="Output file (.csv or .xlsx)")
    pb.add_argument("--json", action="store_true")

    args = parser.parse_args()

    if args.sample:
        _print_sample_csv()
        return

    if not args.cmd:
        parser.print_help()
        return

    if args.cmd == "verify":
        result = verify(
            hts_code=args.hts,
            old_fob=args.old_fob,
            new_fob=args.new_fob,
            origin_country=args.origin,
            old_tariff_pct=args.old_tariff,
            freight_per_unit=args.freight,
            quantity=args.qty,
        )
        if getattr(args, "json", False):
            print(json.dumps(result.to_dict(), indent=2))
        else:
            print(result.display())

    elif args.cmd == "batch":
        try:
            rows = _read_csv(Path(args.input))
        except FileNotFoundError:
            print(f"Error: file not found: {args.input}", file=sys.stderr)
            sys.exit(1)
        except (ValueError, OSError) as e:
            print(f"Error reading file: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"Verifying {len(rows)} quotes…", file=sys.stderr)

        done = [0]
        def progress(n, total):
            print(f"\r  {n}/{total}", end="", flush=True, file=sys.stderr)

        results = verify_batch(
            rows,
            freight_default=args.freight,
            quantity_default=args.qty,
            broker_fee_usd=args.broker,
            workers=min(args.workers, MAX_WORKERS),
            progress_cb=progress,
        )
        print("", file=sys.stderr)

        if getattr(args, "json", False):
            print(json.dumps(results, indent=2))
            return

        # Print summary
        verdicts = [r.get("verdict", "ERROR") for r in results]
        paddings = [r.get("supplier_padding") for r in results if isinstance(r.get("supplier_padding"), (int, float))]
        excessive = [r for r in results if r.get("verdict") in ("EXCESSIVE_PADDING", "NO_TARIFF_APPLIES")]

        print(f"\n{'═'*60}")
        print(f"  Supplier Verification — {len(results)} quotes")
        print(f"{'═'*60}")
        for verdict, label in [
            ("JUSTIFIED",        "Justified"),
            ("CLEAN",            "Clean (no tariff)"),
            ("MINOR_PADDING",    "Minor padding"),
            ("MODERATE_PADDING", "Moderate padding"),
            ("EXCESSIVE_PADDING","Excessive padding"),
            ("NO_TARIFF_APPLIES","No tariff applies"),
            ("ERROR",            "Errors"),
        ]:
            n = verdicts.count(verdict)
            if n:
                print(f"  {label:<28} {n}")
        if paddings:
            print(f"  {'Avg supplier padding':<28} ${sum(paddings)/len(paddings):.2f}/unit")
        print(f"{'═'*60}\n")

        if excessive:
            print("  Suppliers to challenge:\n")
            print(f"  {'SKU':<12} {'Supplier':<18} {'Padding':>10} {'Padding%':>10}  Verdict")
            print(f"  {'─'*12} {'─'*18} {'─'*10} {'─'*10}  {'─'*20}")
            for r in sorted(excessive, key=lambda x: x.get("supplier_padding_pct", 0) or 0, reverse=True):
                print(
                    f"  {str(r.get('sku','')):<12} {str(r.get('supplier','')):<18}"
                    f" ${r.get('supplier_padding', 0):>8.2f}"
                    f" {r.get('supplier_padding_pct', 0):>9.1f}%"
                    f"  {r.get('verdict','')}"
                )
            print()

        out_path = args.out
        if out_path:
            ext = Path(out_path).suffix.lower()
            if ext in (".xlsx", ".xls"):
                write_results_excel(results, Path(out_path))
            else:
                write_results_csv(results, Path(out_path))
            print(f"Output written to: {out_path}")


def _print_sample_csv():
    sample = """\
sku,supplier,product_name,hts_code,origin_country,old_fob,new_fob,old_tariff_pct,freight_per_unit,quantity
SKU-001,Shenzhen Bikes Co,Road Bicycle,8712.00.25.00,CN,45.00,58.00,0,2.50,500
SKU-002,Taiwan Cycle,Mountain Bicycle,8712.00.48.00,TW,85.00,91.00,0,3.00,200
SKU-003,Hanoi Apparel,Men's Cotton T-Shirt,6109.10.00.12,VN,8.50,9.20,0,0.80,1000
SKU-004,Dhaka Garments,Women's Cotton T-Shirt,6109.10.00.12,BD,8.50,12.00,0,0.80,1000
SKU-005,Guangzhou Parts,Rubber Bicycle Tire,4011.50.00.00,CN,6.50,9.50,0,0.50,2000
SKU-006,Seoul Electronics,Wireless Earbuds,8518.30.20.00,KR,18.00,19.50,0,1.00,300
SKU-007,Shanghai Goods,Cotton Hoodie,6110.20.20.10,CN,15.00,21.00,0,1.20,800
"""
    print(sample.strip())


if __name__ == "__main__":
    _cli()
