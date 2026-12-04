"""The tracker workbook: an .xlsx in WorkDrive that staff edit in Zoho Sheet.

Each run downloads the current file (with the cleanup person's edits), merges the
fresh CRM findings into it keyed by Deal ID, and uploads it back as a NEW VERSION
of the same WorkDrive file (same link; WorkDrive keeps the old versions).

Why not the Zoho Sheet API: through the hosted Zoho MCP it returns empty replies
for any newly created workbook (tested 2026-11-23), so the WorkDrive file route
is the reliable one.
"""

import io
from datetime import date, datetime
from typing import Any

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from src.core.logger import get_logger

logger = get_logger("hub.modules.missing_files.workbook")

WD_API = "https://www.zohoapis.com/workdrive/api/v1"
WD_DOWNLOAD = "https://workdrive.zoho.com/api/v1/download/{}"

TODO = "To Do"
SUMMARY = "Summary"
HOWTO = "How to use"

AUTO_COLS = ["Deal ID", "Deal", "Deal Name", "VIN", "Account", "Deal Owner", "Created",
             "Age (days)", "Issue", "Files on deal", "WorkDrive Folder", "Auto Status"]
STAFF_COLS = ["Status", "Notes", "Worked By", "Date Worked"]
HEADERS = AUTO_COLS + STAFF_COLS
WIDTHS = [20, 9, 44, 20, 30, 18, 11, 10, 18, 46, 12, 20, 18, 40, 14, 13]
STATUS_CHOICES = ["To do", "Found & attached", "Can't find", "N/A - not needed"]

ISSUE_NO_FILES = "NO FILES"
ISSUE_NO_REG = "NO REG (7+ days)"

FILL_HEADER = PatternFill("solid", fgColor="1F3864")
FILL_STAFF_HEADER = PatternFill("solid", fgColor="375623")
FILL_NO_FILES = PatternFill("solid", fgColor="F8CBAD")
FILL_NO_REG = PatternFill("solid", fgColor="FFE699")
FILL_FIXED = PatternFill("solid", fgColor="E2EFDA")
WHITE_BOLD = Font(bold=True, color="FFFFFF")
GREY = Font(color="808080")


# ---------------------------------------------------------------- WorkDrive I/O

class WorkDriveFile:
    def __init__(self, zoho_auth: Any, parent_id: str, filename: str, file_id: str = "") -> None:
        self.auth = zoho_auth
        self.parent_id = parent_id
        self.filename = filename
        self.file_id = file_id

    def download(self) -> bytes | None:
        """Current workbook bytes, or None when no file exists yet."""
        if not self.file_id:
            return None
        resp = self.auth.make_request("GET", WD_DOWNLOAD.format(self.file_id), timeout=120)
        if resp.status_code >= 400:
            # Never rebuild from scratch on a failed download — that would wipe her notes.
            raise RuntimeError(f"Download of tracker {self.file_id} failed {resp.status_code}: {resp.text[:200]}")
        return resp.content

    def upload(self, data: bytes) -> str:
        """Upload as a new version of the same-named file; returns its resource id."""
        resp = self.auth.make_request(
            "POST", f"{WD_API}/upload",
            params={"parent_id": self.parent_id, "filename": self.filename, "override-name-exist": "true"},
            files={"content": (self.filename, data,
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            timeout=120,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Upload of tracker failed {resp.status_code}: {resp.text[:300]}")
        rid = resp.json()["data"][0]["attributes"]["resource_id"]
        if self.file_id and rid != self.file_id:
            logger.warning("Upload created a new file %s instead of a version of %s", rid, self.file_id)
        self.file_id = rid
        return rid


# ---------------------------------------------------------------- read / merge

def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


def read_existing(data: bytes | None) -> dict[str, dict]:
    """Rows of the To Do tab keyed by Deal ID (values as text)."""
    if not data:
        return {}
    wb = load_workbook(io.BytesIO(data))
    if TODO not in wb.sheetnames:
        raise RuntimeError(f"Tracker has no '{TODO}' tab — refusing to overwrite it")
    ws = wb[TODO]
    header = [_cell_text(c.value) for c in ws[1]]
    if "Deal ID" not in header:
        raise RuntimeError("Tracker 'To Do' tab has no 'Deal ID' header — refusing to overwrite it")
    rows: dict[str, dict] = {}
    for values in ws.iter_rows(min_row=2, values_only=True):
        rec = {h: _cell_text(v) for h, v in zip(header, values) if h}
        did = rec.get("Deal ID", "")
        if did:
            rows[did] = rec
    return rows


def merge(existing: dict[str, dict], flagged: dict[str, dict], checked_ids: set[str],
          today: str) -> list[dict]:
    """Combine last week's sheet with this run's findings.

    flagged:      deal id -> fresh auto-column values for deals that have a problem now
    checked_ids:  every deal id this run looked at (flagged or not)
    Staff columns are always carried over untouched.
    """
    out: dict[str, dict] = {}
    for did, rec in existing.items():
        row = dict(rec)
        if did in flagged:
            row.update(flagged[did])
            row["Auto Status"] = "Open"
        elif did in checked_ids:
            if not row.get("Auto Status", "").startswith("Fixed"):
                row["Auto Status"] = f"Fixed ✓ {today}"
        elif row.get("Auto Status") == "Open":
            row["Auto Status"] = "Not rechecked (outside window)"
        out[did] = row
    for did, fresh in flagged.items():
        if did not in out:
            row = {h: "" for h in STAFF_COLS}
            row.update(fresh)
            row["Status"] = "To do"
            row["Auto Status"] = "Open"
            out[did] = row

    def sort_key(r: dict):
        open_ = r.get("Auto Status") == "Open"
        issue_rank = 0 if r.get("Issue") == ISSUE_NO_FILES else 1
        try:
            age = -int(r.get("Age (days)") or 0)
        except ValueError:
            age = 0
        return (0 if open_ else 1, issue_rank if open_ else 0, age if open_ else "", r.get("Auto Status", ""))

    return sorted(out.values(), key=sort_key)


# ---------------------------------------------------------------- build

def build(rows: list[dict], refreshed: str, days: int) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = TODO
    ws.append(HEADERS)
    for i, h in enumerate(HEADERS, start=1):
        c = ws.cell(row=1, column=i)
        c.font = WHITE_BOLD
        c.fill = FILL_STAFF_HEADER if h in STAFF_COLS else FILL_HEADER
        c.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = WIDTHS[i - 1]
    ws.freeze_panes = "C2"

    for r_idx, row in enumerate(rows, start=2):
        for c_idx, h in enumerate(HEADERS, start=1):
            val = row.get(h, "")
            if h == "Age (days)" and str(val).isdigit():
                val = int(val)
            ws.cell(row=r_idx, column=c_idx, value=val)
        did = row.get("Deal ID", "")
        deal_cell = ws.cell(row=r_idx, column=HEADERS.index("Deal") + 1, value="Open")
        deal_cell.hyperlink = f"https://crm.zoho.com/crm/tab/Potentials/{did}"
        deal_cell.font = Font(color="0563C1", underline="single")
        wd = row.get("WorkDrive Folder", "")
        if wd.startswith("http"):
            wd_cell = ws.cell(row=r_idx, column=HEADERS.index("WorkDrive Folder") + 1, value="Folder")
            wd_cell.hyperlink = wd
            wd_cell.font = Font(color="0563C1", underline="single")
        status = row.get("Auto Status", "")
        issue_cell = ws.cell(row=r_idx, column=HEADERS.index("Issue") + 1)
        if status == "Open":
            issue_cell.fill = FILL_NO_FILES if row.get("Issue") == ISSUE_NO_FILES else FILL_NO_REG
        else:
            for c_idx in range(1, len(AUTO_COLS) + 1):
                if c_idx != HEADERS.index("Deal") + 1:
                    ws.cell(row=r_idx, column=c_idx).font = GREY
            ws.cell(row=r_idx, column=HEADERS.index("Auto Status") + 1).fill = FILL_FIXED

    last = max(len(rows) + 1, 2)
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{last}"
    dv = DataValidation(type="list", formula1='"' + ",".join(STATUS_CHOICES) + '"', allow_blank=True)
    status_col = get_column_letter(HEADERS.index("Status") + 1)
    dv.add(f"{status_col}2:{status_col}{last + 500}")
    ws.add_data_validation(dv)

    _build_summary(wb.create_sheet(SUMMARY), rows, refreshed, days)
    _build_howto(wb.create_sheet(HOWTO), days)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_summary(ws, rows: list[dict], refreshed: str, days: int) -> None:
    open_rows = [r for r in rows if r.get("Auto Status") == "Open"]
    fixed = [r for r in rows if r.get("Auto Status", "").startswith("Fixed")]
    ws["A1"] = "Missing Deal Files — Summary"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Last refreshed {refreshed} · deals created in the last {days} days · refreshes every Friday morning"
    ws["A2"].font = GREY
    ws.append([])
    ws.append(["Open — NO FILES", sum(1 for r in open_rows if r.get("Issue") == ISSUE_NO_FILES)])
    ws.append(["Open — NO REG (7+ days)", sum(1 for r in open_rows if r.get("Issue") == ISSUE_NO_REG)])
    ws.append(["Fixed so far", len(fixed)])
    ws.append([])
    hdr = ws.max_row + 1
    ws.append(["Deal Owner", "Open: NO FILES", "Open: NO REG", "Open total"])
    for c in ws[hdr]:
        c.font = WHITE_BOLD
        c.fill = FILL_HEADER
    per: dict[str, list[int]] = {}
    for r in open_rows:
        p = per.setdefault(r.get("Deal Owner") or "(none)", [0, 0])
        p[0 if r.get("Issue") == ISSUE_NO_FILES else 1] += 1
    for owner, (nf, nr) in sorted(per.items(), key=lambda kv: -(kv[1][0] + kv[1][1])):
        ws.append([owner, nf, nr, nf + nr])
    for col, w in zip("ABCD", (32, 16, 14, 12)):
        ws.column_dimensions[col].width = w


def _build_howto(ws, days: int) -> None:
    lines = [
        "How to use this tracker",
        "",
        "• Each row is a CRM DMV deal from the last %d days that is missing paperwork." % days,
        "• NO FILES = the deal has zero attachments in CRM (any deal type, older than 2 days).",
        "• NO REG (7+ days) = a Reg Renewal / Title Transfer / IBC-FADV deal that has files,",
        "   but no registration card (no file named REG… / REGISTRATION…) after 7 days.",
        "• Click 'Open' to jump to the deal in CRM. Find the paperwork, attach it to the deal,",
        "   then set Status, add Notes, your name and the date.",
        "• Only edit the GREEN columns (Status, Notes, Worked By, Date Worked).",
        "   The BLUE columns are rewritten every Friday from CRM.",
        "• Every Friday morning the list refreshes: new problem deals are added at the top,",
        "   and deals that now have their files are marked 'Fixed ✓ <date>' automatically.",
        "• Please close this file Thursday night — the Friday refresh replaces it with a new version.",
    ]
    for line in lines:
        ws.append([line])
    ws["A1"].font = Font(bold=True, size=14)
    ws.column_dimensions["A"].width = 100
