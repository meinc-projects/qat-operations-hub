"""Missing Deal Files — RED FLAG list for Heydy (one-off, 2026-12-04, Uni's rules).

Read-only toward CRM. Builds an .xlsx (VIN | Date Issued | Status | What's Missing | Notes),
Status is a dropdown defaulting to "Not Started". Uploading/ticketing is done separately.

Rules (deals created 7-90 days ago, not lost/expired), by service type:
  VIN Verification / VV Mobile            -> red flag only if NO files at all
  Renewals (Reg Renewal, Cox, FADV, ...)  -> needs a REG file
  Title transfers (all transfer types)    -> needs REG + DMV Paperwork
  Duplicate Title / Diligent Effort / Lien Sale -> needs DMV Paperwork
  Other DMV services                      -> red flag only if NO files at all
  Skipped entirely: 2290 taxes, CARB, MCP, EPN, Misc Service Fee
  A deal whose ONLY file(s) are RDFs is never a red flag (DMV hasn't issued anything yet).

    python scripts/missing_files_redflags.py out.xlsx
"""

import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Font, PatternFill  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402

from src.core.zoho_auth import ZohoAuthManager  # noqa: E402
from src.modules.missing_files import crm as crm_mod  # noqa: E402
from src.modules.missing_files.crm import MissingFilesCRM  # noqa: E402

crm_mod.DEAL_FIELDS += ",Service_Types"

LOOKBACK_DAYS = 90
MIN_AGE_DAYS = 7
STATUSES = ["Not Started", "Pending - Notes", "Completed"]

SKIP = re.compile(r"2290|carb|^mcp\b|^epn\b|misc service fee", re.I)
VV = re.compile(r"vin verification|^vv\b", re.I)
PAPERWORK_ONLY = re.compile(r"duplicate title|diligent effort|lien sale", re.I)
TRANSFER = re.compile(r"transfer", re.I)
RENEWAL = re.compile(r"renewal|\bfadv\b|cox|big timin|cruise america|prestige truck", re.I)


def kind(name: str) -> str:
    n = (name or "").strip().lower()
    if re.match(r"r[e]?gist|reg\b|reg ", n) or n.startswith("reg"):
        return "REG"
    if n.startswith("dmv paperwork"):
        return "DMVP"
    if n.startswith("rdf"):
        return "RDF"
    if n.startswith("vv"):
        return "VV"
    return "OTHER"


def service_of(deal: dict) -> str:
    st = deal.get("Service_Types")
    if isinstance(st, list):
        st = ", ".join(st)
    if st:
        return st
    # Fallback: Deal_Name looks like "Reg Renewal - AVRS - <VIN>"; drop the trailing VIN.
    name = deal.get("Deal_Name") or ""
    return name.rsplit(" - ", 1)[0] if " - " in name else name


def what_missing(service: str, files: list[dict]) -> str | None:
    if SKIP.search(service) or "vehicle report" in service.lower():
        return None
    kinds = {kind(f.get("File_Name", "")) for f in files}
    if kinds and kinds <= {"RDF"}:
        return None  # RDF only: DMV hasn't issued anything yet — not a red flag
    if not files:
        return "No files"
    if VV.search(service):
        return None
    if PAPERWORK_ONLY.search(service):
        return None if "DMVP" in kinds else "No DMV Paperwork"
    if TRANSFER.search(service):
        miss = [label for k, label in (("REG", "No REG"), ("DMVP", "No DMV Paperwork")) if k not in kinds]
        return " + ".join(miss) or None
    if RENEWAL.search(service):
        return None if "REG" in kinds else "No REG"
    return None  # other services: any file is enough


def main(out: str) -> None:
    load_dotenv(ROOT / ".env", override=True)
    auth = ZohoAuthManager(
        client_id=os.environ["MISSING_FILES_ZOHO_CLIENT_ID"],
        client_secret=os.environ["MISSING_FILES_ZOHO_CLIENT_SECRET"],
        refresh_token=os.environ["MISSING_FILES_ZOHO_REFRESH_TOKEN"],
        accounts_domain="https://accounts.zoho.com",
        api_domain="https://www.zohoapis.com",
    )
    crm = MissingFilesCRM(auth, "https://www.zohoapis.com")
    now = datetime.now(timezone.utc)
    deals = [d for d in crm.deals_created_since(LOOKBACK_DAYS)
             if (now - datetime.fromisoformat(d["Created_Time"])).days >= MIN_AGE_DAYS]
    print(f"deals 7-90 days old: {len(deals)}")
    files = crm.attachments_bulk([d["id"] for d in deals], workers=6)
    failed = [i for i, f in files.items() if f is None]
    if failed:
        raise SystemExit(f"{len(failed)} attachment lookups failed — not building a short list")

    rows = []
    for d in deals:
        svc = service_of(d)
        miss = what_missing(svc, files[d["id"]])
        if miss:
            vin = d.get("VIN_Number1") or (d.get("Deal_Name") or "").rsplit(" - ", 1)[-1]
            rows.append((vin.strip(), datetime.fromisoformat(d["Created_Time"]).date(), miss, svc, d["id"]))
    rows.sort(key=lambda r: r[1], reverse=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "Red Flags"
    hdr = ["VIN", "Date Issued", "Status", "What's Missing", "Notes", "Service", "CRM Link"]
    ws.append(hdr)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    for vin, dt, miss, svc, did in rows:
        ws.append([vin, dt, "Not Started", miss, "", svc, f"https://crm.zoho.com/crm/tab/Potentials/{did}"])
    last = ws.max_row
    dv = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"', allow_blank=False,
                        showErrorMessage=True, errorTitle="Status", error="Pick a status from the list")
    ws.add_data_validation(dv)
    dv.add(f"C2:C{max(last, 2) + 500}")
    for c in ws["B"][1:]:
        c.number_format = "mm/dd/yyyy"
    for col, w in zip("ABCDEFG", [22, 13, 16, 30, 40, 28, 58]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:G{last}"
    wb.save(out)

    from collections import Counter
    print(f"red flags: {len(rows)}")
    print(Counter(r[2] for r in rows).most_common())
    print(Counter(r[3] for r in rows).most_common(15))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "missing_files_redflags.xlsx")
