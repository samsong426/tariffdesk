"""
Landed cost calculator for US imports.

Builds on hts_client to compute the true all-in cost per unit including:
  - MFN / FTA duty (from Column 1 General or Special rate)
  - Additional Section 301 / USMCA Chapter 99 tariffs
  - Freight, insurance, and customs broker fee

US CBP uses FOB (origin) as the dutiable value for ad valorem rates.
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

import httpx

from hts_client import HTSEntry, lookup, get_rates, _client, _strip_html


# ---------------------------------------------------------------------------
# Country profiles
# ---------------------------------------------------------------------------

# Maps ISO-2 country code → FTA program code as it appears in HTS Special column
# None = no FTA, use Column 1 General rate
FTA_CODES: dict[str, Optional[str]] = {
    "AU": "AU",   # Australia
    "BH": "BH",   # Bahrain
    "CA": None,   # Canada — USMCA handled via Ch. 99 footnotes
    "CL": "CL",   # Chile
    "CO": "CO",   # Colombia
    "IL": "IL",   # Israel
    "JO": "JO",   # Jordan
    "KR": "KR",   # South Korea (KORUS)
    "MA": "MA",   # Morocco
    "MX": None,   # Mexico — USMCA handled via Ch. 99 footnotes
    "OM": "OM",   # Oman
    "PA": "PA",   # Panama
    "PE": "PE",   # Peru
    "SG": "SG",   # Singapore
    "JP": "JP",   # Japan (partial coverage)
    # CN uses Column 1 General + Ch. 99 Section 301 adders
}

# Countries whose Chapter 99 footnote column is "general" (standard importers)
# vs. countries that should use the "other" (Column 2) rate — Cuba, Russia, Belarus, DPRK
COLUMN_2_COUNTRIES = {"CU", "RU", "BY", "KP"}

# Countries that have Section 301 / specific Ch.99 tariff overlays we track
CH99_ADDER_COUNTRIES = {"CN", "MX", "CA"}

COUNTRY_NAMES = {
    "CN": "China", "VN": "Vietnam", "MX": "Mexico", "IN": "India",
    "BD": "Bangladesh", "TH": "Thailand", "TW": "Taiwan", "CA": "Canada",
    "DE": "Germany", "KR": "South Korea", "JP": "Japan", "PH": "Philippines",
    "ID": "Indonesia", "MY": "Malaysia", "PK": "Pakistan", "ET": "Ethiopia",
}


# ---------------------------------------------------------------------------
# Rate parsing
# ---------------------------------------------------------------------------

@dataclass
class ParsedRate:
    """Represents a tariff rate that may be ad valorem, specific, or compound."""
    ad_valorem_pct: float = 0.0        # e.g. 5.5 for 5.5%
    specific_per_kg: float = 0.0       # USD per kg
    specific_per_unit: float = 0.0     # USD per individual unit
    is_free: bool = False
    raw: str = ""
    unparseable: bool = False

    def compute(self, unit_cost_usd: float, weight_kg: float = 0.0) -> float:
        """
        Return duty amount in USD for a single unit.

        Args:
            unit_cost_usd: FOB price per unit in USD (dutiable value basis)
            weight_kg:     weight in kg per unit (needed for specific / compound rates)
        """
        if self.is_free or self.unparseable:
            return 0.0
        duty = (self.ad_valorem_pct / 100.0) * unit_cost_usd
        duty += self.specific_per_kg * weight_kg
        duty += self.specific_per_unit
        return duty


# Regex patterns for rate string parsing
_RE_PCT = re.compile(r"([\d.]+)%")
_RE_CENTS_KG = re.compile(r"([\d.]+)¢/kg", re.IGNORECASE)
_RE_DOLLARS_KG = re.compile(r"\$([\d.]+)/kg", re.IGNORECASE)
_RE_CENTS_TON = re.compile(r"([\d.]+)¢/t\b", re.IGNORECASE)
_RE_DOLLARS_TON = re.compile(r"\$([\d.]+)/t\b", re.IGNORECASE)
_RE_CH99_ADDER = re.compile(r"applicable subheading\s*\+\s*([\d.]+)%", re.IGNORECASE)
_RE_FREE = re.compile(r"^free\b", re.IGNORECASE)


def parse_rate(rate_str: str) -> ParsedRate:
    """
    Parse an HTS rate string into a structured ParsedRate.

    Handles:
      "Free", "5.5%", "11%", "38.6¢/kg + 10%", "$1.24/t", "0.47¢/kg",
      "The duty provided in the applicable subheading + 25%"
    """
    if not rate_str or not rate_str.strip():
        return ParsedRate(is_free=True, raw=rate_str)

    clean = _strip_html(rate_str).strip()

    if _RE_FREE.match(clean):
        return ParsedRate(is_free=True, raw=clean)

    # Chapter 99 "applicable subheading + X%" pattern
    m = _RE_CH99_ADDER.search(clean)
    if m:
        return ParsedRate(ad_valorem_pct=float(m.group(1)), raw=clean)

    r = ParsedRate(raw=clean)

    # Ad valorem: grab all % matches, sum them (handles "38.6¢/kg + 10%")
    for m in _RE_PCT.finditer(clean):
        r.ad_valorem_pct += float(m.group(1))

    # Specific: ¢/kg
    m = _RE_CENTS_KG.search(clean)
    if m:
        r.specific_per_kg += float(m.group(1)) / 100.0

    # Specific: $/kg
    m = _RE_DOLLARS_KG.search(clean)
    if m:
        r.specific_per_kg += float(m.group(1))

    # Specific: ¢/t  (metric ton = 1000 kg, so per-kg = value / 100 / 1000)
    m = _RE_CENTS_TON.search(clean)
    if m:
        r.specific_per_kg += float(m.group(1)) / 100.0 / 1000.0

    # Specific: $/t
    m = _RE_DOLLARS_TON.search(clean)
    if m:
        r.specific_per_kg += float(m.group(1)) / 1000.0

    if r.ad_valorem_pct == 0 and r.specific_per_kg == 0 and r.specific_per_unit == 0:
        r.unparseable = True

    return r


# ---------------------------------------------------------------------------
# FTA / special rate extraction
# ---------------------------------------------------------------------------

def extract_fta_rate(special_rate_str: str, fta_code: str) -> Optional[str]:
    """
    Pull out the rate for a specific FTA from the packed Special rate string.

    E.g. "Free (A+,AU,BH,CL,...) 2.75% (JP)" with fta_code="JP" → "2.75%"
    """
    if not special_rate_str or not fta_code:
        return None
    # Match pattern like "2.75% (JP)" or "Free (...JP...)"
    # Split on segments ending with a parenthesised country list
    # Pattern: <rate> (<countries>)
    segments = re.findall(r"([\w.¢$/+\- ]+?)\s*\(([^)]+)\)", special_rate_str)
    for rate_part, countries_part in segments:
        codes = [c.strip() for c in re.split(r"[,\s]+", countries_part)]
        if fta_code in codes:
            rate = rate_part.strip()
            return rate if rate else "Free"
    return None


# ---------------------------------------------------------------------------
# Chapter 99 additional duty lookup
# ---------------------------------------------------------------------------

@lru_cache(maxsize=256)
def _fetch_ch99_tariffs() -> dict[str, str]:
    """
    Fetch all Chapter 99 tariff entries and return a dict of
    {hts_code: general_rate_string}.  Cached after first call.
    """
    r = _client.get("getRates99", params={"htsno": "9903.88.01", "keyword": ""})
    r.raise_for_status()
    data = r.json()

    result: dict[str, str] = {}
    for block in data:
        for article in block.get("articles", []):
            for t in article.get("tariffs", []):
                htsno = t.get("htsno", "")
                general = _strip_html(t.get("general") or "")
                if htsno and general:
                    result[htsno] = general
    return result


def get_ch99_adder(ch99_code: str) -> ParsedRate:
    """
    Return the additional duty rate for a Chapter 99 overlay code
    (e.g. "9903.88.03" → ParsedRate with ad_valorem_pct=25.0).
    """
    tariffs = _fetch_ch99_tariffs()
    rate_str = tariffs.get(ch99_code, "")
    return parse_rate(rate_str)


def _ch99_applies_to(code: str, country: str) -> bool:
    """
    Return True if a Chapter 99 overlay code is applicable to the given origin country.

    Chapter 99 structure (from USITC HTS descriptions):
      9903.88.XX  → China / Hong Kong only  (Section 301)
      9903.01.01-09 → Mexico (USMCA)
      9903.01.10-19 → Canada (USMCA)
      9903.01.20-24 → China + Hong Kong
      9903.01.25-41 → All countries (broad reciprocal tariff)
      9903.01.43-76 → All countries (phase-in reciprocal tariff)
      9903.01.77-83 → Brazil
      9903.01.84-89 → India
      9903.02.XX   → All countries (anti-circumvention / broad)
      9903.90.XX   → Column 2 countries (Russia, Cuba, etc.)
    """
    c = country.upper()

    if code.startswith("9903.88"):
        return c in {"CN", "HK"}

    if code.startswith("9903.01"):
        digits = code.replace(".", "")  # e.g. "990301" + suffix
        # Extract the two-digit sub-code: "9903.01.XY" → int XY
        parts = code.split(".")
        if len(parts) < 3:
            return False
        try:
            sub = int(parts[2])
        except ValueError:
            return False

        if 1 <= sub <= 9:
            return c == "MX"
        if 10 <= sub <= 19:
            return c in {"CA"}
        if 20 <= sub <= 24:
            return c in {"CN", "HK"}
        if 25 <= sub <= 76:
            # "any country" — but excludes USMCA + Column 2 depending on specific sub-note
            # Conservative: apply to non-USMCA, non-Column-2 countries
            return c not in {"MX", "CA"} and c not in COLUMN_2_COUNTRIES
        if 77 <= sub <= 83:
            return c == "BR"
        if 84 <= sub <= 89:
            return c == "IN"
        return False  # 9903.01.90+ — Brazil sub-notes, conservative default

    if code.startswith("9903.02"):
        # Broad anti-circumvention, applies to all countries
        return True

    if code.startswith("9903.90"):
        return c in COLUMN_2_COUNTRIES

    # Unknown prefix — skip to be safe
    return False


def extract_ch99_codes(footnotes: list[dict], columns: list[str] = ("general",)) -> list[str]:
    """
    Extract Chapter 99 cross-reference codes from an entry's footnote list.

    Args:
        footnotes: the `footnotes` list from an HTSEntry
        columns:   which column(s) to look at — "general" for MFN countries,
                   "other" for Column 2 countries
    """
    codes: list[str] = []
    for fn in footnotes:
        fn_cols = fn.get("columns") or []
        if not any(c in fn_cols for c in columns):
            continue
        value = fn.get("value") or ""
        for match in re.finditer(r"(9903\.\d+\.\d+)", value):
            codes.append(match.group(1))
    return codes


# ---------------------------------------------------------------------------
# Core data model
# ---------------------------------------------------------------------------

@dataclass
class LandedCostResult:
    hts_code: str
    description: str
    origin_country: str
    origin_country_name: str

    # Inputs
    unit_cost_usd: float          # FOB unit cost
    quantity: float
    freight_total_usd: float      # total freight for the shipment
    weight_kg_per_unit: float
    insurance_rate_pct: float     # % of cargo value
    broker_fee_usd: float         # flat broker fee for the shipment

    # Rates (human-readable)
    base_rate_raw: str
    ch99_codes: list[str]
    ch99_rate_raw: str            # combined Chapter 99 adders

    # Computed per-unit amounts
    base_duty_per_unit: float
    ch99_duty_per_unit: float
    freight_per_unit: float
    insurance_per_unit: float
    broker_per_unit: float

    @property
    def total_duty_per_unit(self) -> float:
        return self.base_duty_per_unit + self.ch99_duty_per_unit

    @property
    def unit_landed_cost(self) -> float:
        return (
            self.unit_cost_usd
            + self.total_duty_per_unit
            + self.freight_per_unit
            + self.insurance_per_unit
            + self.broker_per_unit
        )

    @property
    def total_landed_cost(self) -> float:
        return self.unit_landed_cost * self.quantity

    @property
    def effective_duty_rate_pct(self) -> float:
        """Total duty as % of unit FOB cost."""
        if self.unit_cost_usd == 0:
            return 0.0
        return (self.total_duty_per_unit / self.unit_cost_usd) * 100.0

    @property
    def cost_increase_pct(self) -> float:
        """How much landed cost exceeds FOB cost, as a %."""
        if self.unit_cost_usd == 0:
            return 0.0
        return ((self.unit_landed_cost - self.unit_cost_usd) / self.unit_cost_usd) * 100.0

    def display(self) -> str:
        lines = [
            f"{'─'*60}",
            f"  HTS {self.hts_code}  ·  {self.description[:50]}",
            f"  Origin: {self.origin_country_name} ({self.origin_country})",
            f"{'─'*60}",
            f"  FOB unit cost          ${self.unit_cost_usd:>10.4f}",
            f"  Base duty  [{self.base_rate_raw or 'Free':>10}]  ${self.base_duty_per_unit:>10.4f}",
        ]
        if self.ch99_duty_per_unit:
            ch99_label = " + ".join(self.ch99_codes) if self.ch99_codes else "Ch.99"
            lines.append(
                f"  Addl duty  [{self.ch99_rate_raw or ch99_label:>10}]  ${self.ch99_duty_per_unit:>10.4f}"
            )
        lines += [
            f"  Freight per unit       ${self.freight_per_unit:>10.4f}",
        ]
        if self.insurance_per_unit:
            lines.append(f"  Insurance per unit     ${self.insurance_per_unit:>10.4f}")
        if self.broker_per_unit:
            lines.append(f"  Broker fee per unit    ${self.broker_per_unit:>10.4f}")
        lines += [
            f"{'─'*60}",
            f"  LANDED COST / UNIT     ${self.unit_landed_cost:>10.4f}",
            f"  Total ({self.quantity:.0f} units)         ${self.total_landed_cost:>10.2f}",
            f"{'─'*60}",
            f"  Effective duty rate    {self.effective_duty_rate_pct:>9.1f}%",
            f"  Cost increase vs FOB   {self.cost_increase_pct:>9.1f}%",
        ]
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main calculator
# ---------------------------------------------------------------------------

def calculate(
    hts_code: str,
    unit_cost_usd: float,
    quantity: float,
    origin_country: str = "CN",
    freight_total_usd: float = 0.0,
    weight_kg_per_unit: float = 0.0,
    insurance_rate_pct: float = 0.5,
    broker_fee_usd: float = 150.0,
) -> LandedCostResult:
    """
    Calculate landed cost for a US import shipment.

    Args:
        hts_code:           10-digit HTS code, e.g. "8712.00.25.00"
        unit_cost_usd:      FOB price per unit in USD
        quantity:           number of units in the shipment
        origin_country:     ISO-2 country code of origin, default "CN"
        freight_total_usd:  total freight cost for the shipment (USD)
        weight_kg_per_unit: weight per unit in kg (needed for specific rates)
        insurance_rate_pct: cargo insurance as % of cargo value (default 0.5%)
        broker_fee_usd:     flat customs broker fee per shipment (default $150)

    Returns:
        LandedCostResult with full per-unit and total cost breakdown.
    """
    # Fetch full chapter context so we can inherit rates from parent headings
    context = get_rates(hts_code)
    entry = next((e for e in context if e.hts_code == hts_code), None)
    if entry is None:
        raise ValueError(f"HTS code not found: {hts_code}")

    # Statistical sub-entries (e.g. 6109.10.00.12) often have empty rates —
    # inherit from the nearest ancestor that has a rate.
    if not entry.general_rate and not entry.footnotes:
        for candidate in reversed(context[: context.index(entry)]):
            if candidate.general_rate or candidate.footnotes:
                # Use parent's rates/footnotes but keep the original hts_code
                from dataclasses import replace as dc_replace
                entry = dc_replace(
                    entry,
                    general_rate=candidate.general_rate,
                    special_rate=candidate.special_rate or entry.special_rate,
                    other_rate=candidate.other_rate or entry.other_rate,
                    footnotes=candidate.footnotes or entry.footnotes,
                )
                break

    country = origin_country.upper()
    fta_code = FTA_CODES.get(country)
    use_column_2 = country in COLUMN_2_COUNTRIES

    # --- Determine base rate ---
    if use_column_2:
        base_rate_str = entry.other_rate
    elif fta_code and entry.special_rate:
        fta_rate_str = extract_fta_rate(entry.special_rate, fta_code)
        base_rate_str = fta_rate_str if fta_rate_str is not None else entry.general_rate
    else:
        base_rate_str = entry.general_rate

    base_rate = parse_rate(base_rate_str)
    base_duty = base_rate.compute(unit_cost_usd, weight_kg_per_unit)

    # --- Determine Chapter 99 additional duties ---
    # For Column 2 countries, look at "other" column footnotes; for others "general"
    fn_columns = ["other"] if use_column_2 else ["general"]
    all_ch99_codes = extract_ch99_codes(entry.footnotes, columns=fn_columns)
    # Filter to only codes that actually apply to this origin country
    ch99_codes = [c for c in all_ch99_codes if _ch99_applies_to(c, country)]

    ch99_adder_pct_total = 0.0
    ch99_rate_parts: list[str] = []
    for code in ch99_codes:
        adder = get_ch99_adder(code)
        if not adder.is_free and not adder.unparseable:
            ch99_adder_pct_total += adder.ad_valorem_pct
            if adder.ad_valorem_pct:
                ch99_rate_parts.append(f"+{adder.ad_valorem_pct:.0f}%")

    ch99_duty = (ch99_adder_pct_total / 100.0) * unit_cost_usd
    ch99_rate_raw = " ".join(ch99_rate_parts)

    # --- Other per-unit costs ---
    freight_per_unit = freight_total_usd / quantity if quantity else 0.0
    cargo_value = unit_cost_usd * quantity
    insurance_per_unit = (insurance_rate_pct / 100.0) * cargo_value / quantity if quantity else 0.0
    broker_per_unit = broker_fee_usd / quantity if quantity else 0.0

    return LandedCostResult(
        hts_code=hts_code,
        description=entry.description,
        origin_country=country,
        origin_country_name=COUNTRY_NAMES.get(country, country),
        unit_cost_usd=unit_cost_usd,
        quantity=quantity,
        freight_total_usd=freight_total_usd,
        weight_kg_per_unit=weight_kg_per_unit,
        insurance_rate_pct=insurance_rate_pct,
        broker_fee_usd=broker_fee_usd,
        base_rate_raw=base_rate_str,
        ch99_codes=ch99_codes,
        ch99_rate_raw=ch99_rate_raw,
        base_duty_per_unit=base_duty,
        ch99_duty_per_unit=ch99_duty,
        freight_per_unit=freight_per_unit,
        insurance_per_unit=insurance_per_unit,
        broker_per_unit=broker_per_unit,
    )


def compare_sourcing(
    hts_code: str,
    unit_cost_by_country: dict[str, float],
    quantity: float,
    freight_total_usd: float = 0.0,
    weight_kg_per_unit: float = 0.0,
    insurance_rate_pct: float = 0.5,
    broker_fee_usd: float = 150.0,
) -> list[LandedCostResult]:
    """
    Compare landed cost for the same product sourced from multiple countries.

    Args:
        hts_code:               10-digit HTS code
        unit_cost_by_country:   dict of {ISO-2 country: FOB unit cost USD}
                                (costs can differ because supplier quotes differ)
        quantity:               shipment size in units
        freight_total_usd:      total freight cost (same for all sources unless overridden)
        weight_kg_per_unit:     weight per unit in kg
        insurance_rate_pct:     cargo insurance % of value
        broker_fee_usd:         flat broker fee per shipment

    Returns:
        List of LandedCostResult objects sorted cheapest landed cost first.
    """
    results = []
    for country, unit_cost in unit_cost_by_country.items():
        result = calculate(
            hts_code=hts_code,
            unit_cost_usd=unit_cost,
            quantity=quantity,
            origin_country=country,
            freight_total_usd=freight_total_usd,
            weight_kg_per_unit=weight_kg_per_unit,
            insurance_rate_pct=insurance_rate_pct,
            broker_fee_usd=broker_fee_usd,
        )
        results.append(result)

    return sorted(results, key=lambda r: r.unit_landed_cost)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli():
    import argparse, json, sys

    parser = argparse.ArgumentParser(
        description="Calculate landed cost for US imports",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Single shipment
  python landed_cost.py calc 8712.00.25.00 --cost 45 --qty 500 --origin CN --freight 1200

  # Compare sourcing countries (costs may differ per supplier)
  python landed_cost.py compare 8712.00.25.00 \\
      --source CN:45 VN:52 TW:58 \\
      --qty 500 --freight 1200

  # JSON output for programmatic use
  python landed_cost.py calc 6109.10.00.12 --cost 8.50 --qty 1000 --origin BD --freight 800 --json
        """,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("calc", help="Calculate landed cost for a single origin")
    p.add_argument("hts_code")
    p.add_argument("--cost", type=float, required=True, help="FOB unit cost in USD")
    p.add_argument("--qty", type=float, required=True, help="Number of units")
    p.add_argument("--origin", default="CN", help="ISO-2 origin country code (default: CN)")
    p.add_argument("--freight", type=float, default=0.0, help="Total freight USD")
    p.add_argument("--weight-kg", type=float, default=0.0, help="Weight per unit in kg")
    p.add_argument("--insurance", type=float, default=0.5, help="Insurance rate %% (default 0.5)")
    p.add_argument("--broker", type=float, default=150.0, help="Broker fee USD (default 150)")
    p.add_argument("--json", action="store_true")

    p2 = sub.add_parser("compare", help="Compare landed cost across multiple sourcing countries")
    p2.add_argument("hts_code")
    p2.add_argument("--source", nargs="+", required=True,
                    metavar="COUNTRY:COST",
                    help="Country and FOB cost pairs, e.g. CN:45 VN:52 TW:58")
    p2.add_argument("--qty", type=float, required=True)
    p2.add_argument("--freight", type=float, default=0.0)
    p2.add_argument("--weight-kg", type=float, default=0.0)
    p2.add_argument("--insurance", type=float, default=0.5)
    p2.add_argument("--broker", type=float, default=150.0)
    p2.add_argument("--json", action="store_true")

    args = parser.parse_args()

    try:
        if args.cmd == "calc":
            result = calculate(
                hts_code=args.hts_code,
                unit_cost_usd=args.cost,
                quantity=args.qty,
                origin_country=args.origin,
                freight_total_usd=args.freight,
                weight_kg_per_unit=args.weight_kg,
                insurance_rate_pct=args.insurance,
                broker_fee_usd=args.broker,
            )
            if getattr(args, "json", False):
                print(json.dumps({
                    "hts_code": result.hts_code,
                    "description": result.description,
                    "origin": result.origin_country,
                    "unit_cost_usd": result.unit_cost_usd,
                    "base_duty_per_unit": round(result.base_duty_per_unit, 4),
                    "ch99_duty_per_unit": round(result.ch99_duty_per_unit, 4),
                    "freight_per_unit": round(result.freight_per_unit, 4),
                    "insurance_per_unit": round(result.insurance_per_unit, 4),
                    "broker_per_unit": round(result.broker_per_unit, 4),
                    "unit_landed_cost": round(result.unit_landed_cost, 4),
                    "total_landed_cost": round(result.total_landed_cost, 2),
                    "effective_duty_rate_pct": round(result.effective_duty_rate_pct, 2),
                    "cost_increase_pct": round(result.cost_increase_pct, 2),
                    "base_rate_raw": result.base_rate_raw,
                    "ch99_codes": result.ch99_codes,
                    "ch99_rate_raw": result.ch99_rate_raw,
                }, indent=2))
            else:
                print(result.display())

        elif args.cmd == "compare":
            country_costs: dict[str, float] = {}
            for pair in args.source:
                country, cost_str = pair.split(":")
                country_costs[country.upper()] = float(cost_str)

            results = compare_sourcing(
                hts_code=args.hts_code,
                unit_cost_by_country=country_costs,
                quantity=args.qty,
                freight_total_usd=args.freight,
                weight_kg_per_unit=args.weight_kg,
                insurance_rate_pct=args.insurance,
                broker_fee_usd=args.broker,
            )

            if getattr(args, "json", False):
                print(json.dumps([{
                    "origin": r.origin_country,
                    "origin_name": r.origin_country_name,
                    "fob_unit_cost": r.unit_cost_usd,
                    "unit_landed_cost": round(r.unit_landed_cost, 4),
                    "total_landed_cost": round(r.total_landed_cost, 2),
                    "effective_duty_rate_pct": round(r.effective_duty_rate_pct, 2),
                    "cost_increase_pct": round(r.cost_increase_pct, 2),
                } for r in results], indent=2))
            else:
                print(f"\nSourcing comparison for HTS {args.hts_code}  ·  {results[0].description[:50]}")
                print(f"{'─'*80}")
                print(f"{'Rank':<5} {'Country':<18} {'FOB/unit':>10} {'Duty/unit':>10} {'Addl/unit':>10} {'Total/unit':>12} {'Eff. duty':>10}")
                print(f"{'─'*80}")
                for rank, r in enumerate(results, 1):
                    marker = " ✓" if rank == 1 else "  "
                    print(
                        f"{rank:<3}{marker} {r.origin_country_name:<18}"
                        f" ${r.unit_cost_usd:>8.2f}"
                        f" ${r.base_duty_per_unit:>8.2f}"
                        f" ${r.ch99_duty_per_unit:>8.2f}"
                        f" ${r.unit_landed_cost:>10.2f}"
                        f"  {r.effective_duty_rate_pct:>8.1f}%"
                    )
                print(f"{'─'*80}")
                savings = results[-1].unit_landed_cost - results[0].unit_landed_cost
                if savings > 0:
                    print(f"\n  Best source saves ${savings:.2f}/unit vs worst  "
                          f"(${savings * args.qty:,.0f} on {args.qty:.0f} units)")

    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except httpx.HTTPStatusError as e:
        print(f"HTTP error {e.response.status_code}: {e.request.url}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    _cli()
