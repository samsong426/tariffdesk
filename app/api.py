"""
TariffDesk local FastAPI backend.

All routes are served on 127.0.0.1 only — nothing is exposed to the network.
Static UI files (HTML/CSS/JS) are served from app/ui/.
"""

import platform
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

if getattr(sys, "frozen", False):
    _REPO_ROOT = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    _REPO_ROOT = Path(__file__).parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from hts_client import get_current_release
from hts_client import lookup as hts_lookup
from hts_client import search as hts_search
from landed_cost import COUNTRY_NAMES, calculate, compare_sourcing
from catalog_reprice import (
    RepricingDefaults,
    read_catalog,
    reprice_catalog,
    write_excel as reprice_write_excel,
)
from supplier_verify import (
    verify as sv_verify,
    verify_batch,
    write_results_excel as sv_write_excel,
)
from supplier_verify import _read_csv as sv_read_csv

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

app = FastAPI(title="TariffDesk", docs_url=None, redoc_url=None)

if getattr(sys, "frozen", False):
    _UI_DIR = Path(sys._MEIPASS) / "app" / "ui"  # type: ignore[attr-defined]
else:
    _UI_DIR = Path(__file__).parent / "ui"


# ---------------------------------------------------------------------------
# HTS endpoints
# ---------------------------------------------------------------------------

@app.get("/api/release")
def release():
    try:
        r = get_current_release()
        return {"name": r.name, "title": r.title}
    except Exception as e:
        raise HTTPException(503, f"USITC API unavailable: {e}")


@app.get("/api/search")
def search(
    keyword: str = Query(..., min_length=2),
    classifiable_only: bool = False,
):
    try:
        results = hts_search(keyword)
    except Exception as e:
        raise HTTPException(503, f"USITC API error: {e}")

    if classifiable_only:
        results = [e for e in results if e.is_classifiable]

    return [
        {
            "hts_code": e.hts_code,
            "description": e.description,
            "general_rate": e.general_rate,
            "special_rate": e.special_rate,
            "other_rate": e.other_rate,
            "is_classifiable": e.is_classifiable,
        }
        for e in results[:150]
    ]


@app.get("/api/lookup")
def lookup(code: str = Query(..., min_length=4)):
    try:
        entry = hts_lookup(code)
    except Exception as e:
        raise HTTPException(503, f"USITC API error: {e}")

    if not entry:
        raise HTTPException(404, f"HTS code not found: {code}")

    return {
        "hts_code": entry.hts_code,
        "description": entry.description,
        "general_rate": entry.general_rate,
        "special_rate": entry.special_rate,
        "other_rate": entry.other_rate,
    }


@app.get("/api/countries")
def countries():
    return [
        {"code": code, "name": name}
        for code, name in sorted(COUNTRY_NAMES.items(), key=lambda x: x[1])
    ]


# ---------------------------------------------------------------------------
# Landed cost endpoints
# ---------------------------------------------------------------------------

class CalcRequest(BaseModel):
    hts_code: str
    unit_cost_usd: float
    quantity: float
    origin_country: str = "CN"
    freight_total_usd: float = 0.0
    weight_kg_per_unit: float = 0.0
    insurance_rate_pct: float = 0.5
    broker_fee_usd: float = 150.0


@app.post("/api/calc")
def calc(req: CalcRequest):
    try:
        r = calculate(
            hts_code=req.hts_code,
            unit_cost_usd=req.unit_cost_usd,
            quantity=req.quantity,
            origin_country=req.origin_country,
            freight_total_usd=req.freight_total_usd,
            weight_kg_per_unit=req.weight_kg_per_unit,
            insurance_rate_pct=req.insurance_rate_pct,
            broker_fee_usd=req.broker_fee_usd,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(503, f"Lookup error: {e}")

    return {
        "hts_code": r.hts_code,
        "description": r.description,
        "origin_country": r.origin_country,
        "origin_country_name": r.origin_country_name,
        "unit_cost_usd": r.unit_cost_usd,
        "base_rate_raw": r.base_rate_raw or "Free",
        "ch99_codes": r.ch99_codes,
        "ch99_rate_raw": r.ch99_rate_raw,
        "ch99_scope_method": r.ch99_scope_method,
        "base_duty_per_unit": round(r.base_duty_per_unit, 4),
        "ch99_duty_per_unit": round(r.ch99_duty_per_unit, 4),
        "total_duty_per_unit": round(r.total_duty_per_unit, 4),
        "freight_per_unit": round(r.freight_per_unit, 4),
        "insurance_per_unit": round(r.insurance_per_unit, 4),
        "broker_per_unit": round(r.broker_per_unit, 4),
        "unit_landed_cost": round(r.unit_landed_cost, 4),
        "total_landed_cost": round(r.total_landed_cost, 2),
        "effective_duty_rate_pct": round(r.effective_duty_rate_pct, 2),
        "cost_increase_pct": round(r.cost_increase_pct, 2),
    }


class SourceEntry(BaseModel):
    country: str
    cost: float


class CompareRequest(BaseModel):
    hts_code: str
    sources: list[SourceEntry]
    quantity: float
    freight_total_usd: float = 0.0
    weight_kg_per_unit: float = 0.0
    insurance_rate_pct: float = 0.5
    broker_fee_usd: float = 150.0


@app.post("/api/compare")
def compare(req: CompareRequest):
    if len(req.sources) < 2:
        raise HTTPException(400, "Provide at least 2 source countries to compare")
    try:
        results = compare_sourcing(
            hts_code=req.hts_code,
            unit_cost_by_country={s.country: s.cost for s in req.sources},
            quantity=req.quantity,
            freight_total_usd=req.freight_total_usd,
            weight_kg_per_unit=req.weight_kg_per_unit,
            insurance_rate_pct=req.insurance_rate_pct,
            broker_fee_usd=req.broker_fee_usd,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(503, f"Lookup error: {e}")

    return [
        {
            "rank": i + 1,
            "origin_country": r.origin_country,
            "origin_country_name": r.origin_country_name,
            "unit_cost_usd": r.unit_cost_usd,
            "base_rate_raw": r.base_rate_raw or "Free",
            "ch99_rate_raw": r.ch99_rate_raw,
            "base_duty_per_unit": round(r.base_duty_per_unit, 4),
            "ch99_duty_per_unit": round(r.ch99_duty_per_unit, 4),
            "unit_landed_cost": round(r.unit_landed_cost, 4),
            "total_landed_cost": round(r.total_landed_cost, 2),
            "effective_duty_rate_pct": round(r.effective_duty_rate_pct, 2),
        }
        for i, r in enumerate(results)
    ]


# ---------------------------------------------------------------------------
# Catalog repricing endpoints
# ---------------------------------------------------------------------------

@app.post("/api/reprice/batch")
async def reprice_batch(
    file: UploadFile = File(...),
    margin: float = Query(50.0),
    freight: float = Query(2.0),
    broker: float = Query(150.0),
    insurance: float = Query(0.5),
    workers: int = Query(8),
):
    suffix = Path(file.filename or "upload.csv").suffix or ".csv"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = Path(tmp.name)

    try:
        defaults = RepricingDefaults(
            target_margin_pct=margin,
            freight_per_unit_usd=freight,
            broker_fee_usd=broker,
            insurance_rate_pct=insurance,
            workers=min(workers, 32),
        )
        rows = read_catalog(str(tmp_path), defaults)
        results = reprice_catalog(rows, defaults)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = Path.home() / "Downloads" / f"tariffdesk_repriced_{timestamp}.xlsx"
        reprice_write_excel(results, str(out_path))

        return {
            "count": len(results),
            "errors": sum(1 for r in results if r.action == "ERROR"),
            "raise_count": sum(1 for r in results if r.action == "RAISE"),
            "lower_count": sum(1 for r in results if r.action == "LOWER"),
            "output_path": str(out_path),
            "results": [r.to_dict() for r in results],
        }
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))
    finally:
        tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Supplier verification endpoints
# ---------------------------------------------------------------------------

class VerifyRequest(BaseModel):
    hts_code: str
    origin_country: str = "CN"
    old_fob: float
    new_fob: float
    old_tariff_pct: float = 0.0
    freight_per_unit: float = 2.0
    quantity: float = 100.0


@app.post("/api/verify/single")
def verify_single(req: VerifyRequest):
    try:
        result = sv_verify(
            hts_code=req.hts_code,
            old_fob=req.old_fob,
            new_fob=req.new_fob,
            origin_country=req.origin_country,
            old_tariff_pct=req.old_tariff_pct,
            freight_per_unit=req.freight_per_unit,
            quantity=req.quantity,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(503, f"Lookup error: {e}")

    return result.to_dict()


@app.post("/api/verify/batch")
async def verify_batch_upload(
    file: UploadFile = File(...),
    freight: float = Query(2.0),
    workers: int = Query(8),
):
    suffix = Path(file.filename or "upload.csv").suffix or ".csv"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = Path(tmp.name)

    try:
        rows = sv_read_csv(tmp_path)
        results = verify_batch(
            rows,
            freight_default=freight,
            workers=min(workers, 32),
        )

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = Path.home() / "Downloads" / f"tariffdesk_verification_{timestamp}.xlsx"
        sv_write_excel(results, out_path)

        return {
            "count": len(results),
            "output_path": str(out_path),
            "results": results,
        }
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))
    finally:
        tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Sample CSV downloads
# ---------------------------------------------------------------------------

_SAMPLE_CATALOG = (
    "sku,product_name,hts_code,origin_country,unit_cost_usd,current_price_usd,target_margin_pct,freight_per_unit_usd,weight_kg,quantity\n"
    "SKU-001,Road Bicycle (light),8712.00.25.00,CN,45.00,89.99,,2.50,8.5,200\n"
    "SKU-002,Mountain Bicycle,8712.00.48.00,TW,85.00,179.99,,3.00,12.0,100\n"
    "SKU-003,Bicycle Helmet,6506.10.30,CN,12.00,34.99,55,,0.4,500\n"
    "SKU-004,Men's Cotton T-Shirt,6109.10.00.12,BD,8.50,24.99,,0.80,0.25,1000\n"
    "SKU-005,Women's Cotton T-Shirt,6109.10.00.12,VN,9.00,24.99,60,0.80,0.25,800\n"
)

_SAMPLE_SUPPLIERS = (
    "sku,supplier,product_name,hts_code,origin_country,old_fob,new_fob,old_tariff_pct,freight_per_unit,quantity\n"
    "SKU-001,Shenzhen Bikes Co,Road Bicycle,8712.00.25.00,CN,45.00,58.00,0,2.50,500\n"
    "SKU-002,Taiwan Cycle,Mountain Bicycle,8712.00.48.00,TW,85.00,91.00,0,3.00,200\n"
    "SKU-003,Hanoi Apparel,Men's Cotton T-Shirt,6109.10.00.12,VN,8.50,9.20,0,0.80,1000\n"
)


@app.get("/api/sample/catalog")
def sample_catalog():
    return Response(
        content=_SAMPLE_CATALOG,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sample_catalog.csv"},
    )


@app.get("/api/sample/suppliers")
def sample_suppliers():
    return Response(
        content=_SAMPLE_SUPPLIERS,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sample_supplier_quotes.csv"},
    )


# ---------------------------------------------------------------------------
# Open a local file with the OS default application
# ---------------------------------------------------------------------------

@app.get("/api/open-file")
def open_file(path: str = Query(...)):
    target = Path(path)
    if not target.exists():
        raise HTTPException(404, f"File not found: {path}")
    try:
        system = platform.system()
        if system == "Darwin":
            subprocess.Popen(["open", str(target)])
        elif system == "Windows":
            subprocess.Popen(["explorer", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return {"ok": True}
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# Static UI — mounted last so all /api/* routes above take priority
# ---------------------------------------------------------------------------
app.mount("/", StaticFiles(directory=str(_UI_DIR), html=True), name="static")
