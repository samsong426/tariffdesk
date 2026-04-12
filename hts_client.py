"""
USITC HTS (Harmonized Tariff Schedule) API client.

Wraps the public USITC HTS REST API at hts.usitc.gov/reststop/
Key endpoints:
  - search?keyword=...            -> keyword search across all HTS descriptions
  - getRates?htsno=...&keyword=.. -> full rate context for a specific HTS code
  - currentRelease                -> current HTS revision name
  - releaseList                   -> all available releases
"""

import re
import httpx
from dataclasses import dataclass, field
from typing import Optional


BASE_URL = "https://hts.usitc.gov/reststop/"

_client = httpx.Client(
    base_url=BASE_URL,
    headers={"Accept": "application/json"},
    timeout=15.0,
    follow_redirects=True,
)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class HTSEntry:
    hts_code: str                   # e.g. "8712.00.15.00"
    description: str
    general_rate: str               # MFN / Column 1 rate  (e.g. "5.5%", "Free")
    special_rate: str               # GSP / FTA rate column
    other_rate: str                 # Column 2 (non-MFN) rate
    units: list[str] = field(default_factory=list)
    footnotes: list[dict] = field(default_factory=list)
    indent_level: int = 0

    @property
    def is_classifiable(self) -> bool:
        """True if this is a full 10-digit statistical suffix entry."""
        return bool(self.hts_code and len(self.hts_code.replace(".", "")) >= 8)

    def __str__(self) -> str:
        rate_str = f"General: {self.general_rate or '—'}"
        if self.special_rate:
            rate_str += f"  Special: {self.special_rate}"
        if self.other_rate:
            rate_str += f"  Other: {self.other_rate}"
        units_str = f"  [{', '.join(self.units)}]" if self.units else ""
        return f"{self.hts_code:<16} {self.description[:70]:<70}  {rate_str}{units_str}"


@dataclass
class Release:
    name: str
    description: str
    title: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FOOTNOTE_MARKER_RE = re.compile(r"\s*\d+/")
_WHITESPACE_RE = re.compile(r"\s+")


def _strip_html(text: str) -> str:
    if not text:
        return text
    # Remove HTML tags (including footnote <span> markers like "1/")
    cleaned = _HTML_TAG_RE.sub("", text)
    # Remove bare footnote markers like " 1/" or "2/" left after tag removal
    cleaned = _FOOTNOTE_MARKER_RE.sub("", cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _parse_entry(raw: dict) -> HTSEntry:
    return HTSEntry(
        hts_code=raw.get("htsno", ""),
        description=_strip_html(raw.get("description") or ""),
        general_rate=_strip_html(raw.get("general") or ""),
        special_rate=_strip_html(raw.get("special") or ""),
        other_rate=_strip_html(raw.get("other") or ""),
        units=raw.get("units") or [],
        footnotes=raw.get("footnotes") or [],
        indent_level=int(raw.get("indent") or 0),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_current_release() -> Release:
    """Return the currently active HTS revision."""
    r = _client.get("currentRelease")
    r.raise_for_status()
    data = r.json()
    return Release(
        name=data["name"],
        description=data["description"],
        title=data["title"],
    )


def get_release_list() -> list[Release]:
    """Return all available HTS releases (current + archive)."""
    r = _client.get("releaseList")
    r.raise_for_status()
    return [
        Release(name=d["name"], description=d.get("description", ""), title=d.get("title", ""))
        for d in r.json()
    ]


def search(keyword: str) -> list[HTSEntry]:
    """
    Search HTS descriptions by keyword.

    Returns matching entries sorted by HTS code.  The list may include
    parent heading rows (no statistical suffix) as context, plus the
    actual classifiable 10-digit rows.

    Args:
        keyword: free-text search, e.g. "bicycle" or "cotton t-shirt"

    Returns:
        List of HTSEntry objects, ordered as returned by the API.
    """
    if not keyword.strip():
        raise ValueError("keyword must not be empty")

    r = _client.get("search", params={"keyword": keyword.strip()})
    r.raise_for_status()

    entries = [_parse_entry(item) for item in r.json()]
    return entries


def get_rates(hts_code: str, keyword: str = "") -> list[HTSEntry]:
    """
    Retrieve the full rate context for a specific HTS code.

    The API returns the entire chapter/heading block containing the
    requested code so callers can see parent headings for context.
    Use the `is_classifiable` property to filter to leaf nodes.

    Args:
        hts_code: HTS code in any format — "8712.00.15.00", "8712001500", "8712.00"
        keyword:  Optional highlight keyword (passed straight to the API)

    Returns:
        List of HTSEntry objects covering the chapter/heading context.
    """
    # Normalise to dotted format so the API is happy
    clean = re.sub(r"[.\s]", "", hts_code)
    if len(clean) >= 10:
        formatted = f"{clean[:4]}.{clean[4:6]}.{clean[6:8]}.{clean[8:10]}"
    elif len(clean) >= 8:
        formatted = f"{clean[:4]}.{clean[4:6]}.{clean[6:8]}"
    elif len(clean) >= 6:
        formatted = f"{clean[:4]}.{clean[4:6]}"
    else:
        formatted = clean

    # Chapter 99 codes use a different endpoint that returns a nested structure:
    #   [{title, articles: [{tariffs: [<entry>, ...]}]}]
    # Regular getRates returns a flat list of entry dicts.
    if clean.startswith("99"):
        r = _client.get("getRates99", params={"htsno": formatted, "keyword": keyword})
        r.raise_for_status()
        entries: list[HTSEntry] = []
        for block in r.json():
            for article in block.get("articles", []):
                for tariff in article.get("tariffs", []):
                    entries.append(_parse_entry(tariff))
        return entries

    r = _client.get("getRates", params={"htsno": formatted, "keyword": keyword})
    r.raise_for_status()
    return [_parse_entry(item) for item in r.json()]


def lookup(hts_code: str) -> Optional[HTSEntry]:
    """
    Return the entry that matches hts_code.

    Tries exact match first; if not found, falls back to the closest parent
    heading in the same chapter context (useful when a 10-digit statistical
    suffix doesn't exist in the current HTS revision).
    """
    entries = get_rates(hts_code)

    # 1. Exact match
    for entry in entries:
        if entry.hts_code == hts_code:
            return entry

    # 2. Prefix match — find the longest code that is a prefix of hts_code
    clean = hts_code.replace(".", "")
    best: Optional[HTSEntry] = None
    best_len = 0
    for entry in entries:
        if not entry.hts_code:
            continue
        entry_clean = entry.hts_code.replace(".", "")
        if clean.startswith(entry_clean) and len(entry_clean) > best_len:
            best = entry
            best_len = len(entry_clean)

    return best


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli():
    import argparse, json, sys

    parser = argparse.ArgumentParser(
        description="Query the USITC Harmonized Tariff Schedule",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python hts_client.py search "cotton t-shirt"
  python hts_client.py search bicycle --json
  python hts_client.py rates 8712.00.15.00
  python hts_client.py lookup 6109.10.00.12
  python hts_client.py release
        """,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_search = sub.add_parser("search", help="Search HTS by keyword")
    p_search.add_argument("keyword")
    p_search.add_argument("--json", action="store_true", help="Output raw JSON")
    p_search.add_argument("--classifiable-only", action="store_true",
                          help="Only show 10-digit classifiable entries")

    p_rates = sub.add_parser("rates", help="Get rates for an HTS code (returns full chapter context)")
    p_rates.add_argument("hts_code")
    p_rates.add_argument("--json", action="store_true")

    p_lookup = sub.add_parser("lookup", help="Look up a single exact HTS code")
    p_lookup.add_argument("hts_code")
    p_lookup.add_argument("--json", action="store_true")

    sub.add_parser("release", help="Show current HTS release")

    args = parser.parse_args()

    try:
        if args.cmd == "release":
            rel = get_current_release()
            print(f"Current HTS release: {rel.title} ({rel.name})")

        elif args.cmd == "search":
            results = search(args.keyword)
            if getattr(args, "classifiable_only", False):
                results = [e for e in results if e.is_classifiable]

            if getattr(args, "json", False):
                print(json.dumps([vars(e) for e in results], indent=2))
            else:
                print(f"Found {len(results)} result(s) for '{args.keyword}':\n")
                for entry in results:
                    print(str(entry))

        elif args.cmd == "rates":
            results = get_rates(args.hts_code)
            if getattr(args, "json", False):
                print(json.dumps([vars(e) for e in results], indent=2))
            else:
                print(f"HTS context for {args.hts_code}:\n")
                for entry in results:
                    marker = ">>>" if entry.hts_code == args.hts_code else "   "
                    print(f"{marker} {entry}")

        elif args.cmd == "lookup":
            entry = lookup(args.hts_code)
            if entry is None:
                print(f"No entry found for {args.hts_code}", file=sys.stderr)
                sys.exit(1)
            if getattr(args, "json", False):
                print(json.dumps(vars(entry), indent=2))
            else:
                print(entry)

    except httpx.HTTPStatusError as e:
        print(f"HTTP error {e.response.status_code}: {e.request.url}", file=sys.stderr)
        sys.exit(1)
    except httpx.RequestError as e:
        print(f"Request failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    _cli()
