"""Missing Deal Files tracker.

Weekly (Friday) list of CRM DMV deals whose paperwork never got attached, written to
an .xlsx tracker in WorkDrive that the file-cleanup person works through in Zoho Sheet.

Flags (deals created in the last MISSING_FILES_LOOKBACK_DAYS days, not lost/expired):
  NO FILES          — zero attachments and older than 2 days (any deal type)
  NO REG (7+ days)  — Reg Renewal / Title Transfer / IBC-FADV type deal that has files but
                      none named REG…/REGISTRATION…, and is older than 7 days

Read-only toward CRM. Writes only the tracker file (a new WorkDrive version each run).

    python src/main.py --run missing_files --dry-run   # builds data/missing_files_preview.xlsx only
    python src/main.py --run missing_files             # refreshes the WorkDrive tracker
"""

import os
import re
import time
from datetime import datetime, timezone
from typing import Any

from src.core.logger import get_logger
from src.core.module_registry import BaseModule, HubContext
from src.core.zoho_auth import ZohoAuthManager
from src.modules.missing_files import workbook as wbk
from src.modules.missing_files.crm import MissingFilesCRM

logger = get_logger("hub.modules.missing_files.module")

NO_FILES_MIN_AGE = 2
NO_REG_MIN_AGE = 7
# Deal_Name prefixes look like "Reg Renewal - AVRS - VIN", "FADV - IBC - VIN",
# "RAM Title Transfer AVRS - VIN", "Cox Renewal - VIN" …
_REG_EXPECTED = re.compile(r"renewal|transfer|\bfadv\b|\bibc\b", re.I)
_REG_FILE = re.compile(r"^\s*reg", re.I)  # REG, REGISTRATION, REG CARD, typos like REGISTRATIOON


def reg_expected(deal_name: str) -> bool:
    prefix = (deal_name or "").rsplit(" - ", 1)[0]  # drop the trailing VIN
    return bool(_REG_EXPECTED.search(prefix))


def has_reg(files: list[dict]) -> bool:
    return any(_REG_FILE.match(f.get("File_Name") or "") for f in files)


def age_days(created: str, now: datetime) -> int:
    try:
        return (now - datetime.fromisoformat(created)).days
    except (TypeError, ValueError):
        return 0


class MissingFilesModule(BaseModule):
    def __init__(self, hub_context: HubContext) -> None:
        super().__init__(hub_context)
        self._last: dict = {}

    def name(self) -> str:
        return "missing_files"

    def get_status(self) -> dict:
        return {"module": self.name(), "last_run": self._last or None}

    # ------------------------------------------------------------------

    def _auth(self) -> Any:
        """The hub's own Zoho client is dead (invalid_client since Nov 2026), so this module
        runs on its own credentials when MISSING_FILES_ZOHO_* are set."""
        cid = os.getenv("MISSING_FILES_ZOHO_CLIENT_ID", "").strip()
        if not cid:
            return self.ctx.zoho_auth
        cfg = self.ctx.config.zoho
        return ZohoAuthManager(
            client_id=cid,
            client_secret=os.getenv("MISSING_FILES_ZOHO_CLIENT_SECRET", "").strip(),
            refresh_token=os.getenv("MISSING_FILES_ZOHO_REFRESH_TOKEN", "").strip(),
            accounts_domain=cfg.accounts_domain,
            api_domain=cfg.api_domain,
        )

    def run(self, dry_run: bool = False, **_: Any) -> dict:
        t0 = time.time()
        days = int(os.getenv("MISSING_FILES_LOOKBACK_DAYS", "90") or 90)
        run_id = self.ctx.metrics.start_run(self.name())
        try:
            auth = self._auth()
            crm = MissingFilesCRM(auth, self.ctx.config.zoho.api_domain)
            now = datetime.now(timezone.utc)
            today = datetime.now().strftime("%Y-%m-%d")

            deals = crm.deals_created_since(days)
            self.ctx.metrics.update_run_counts(run_id, total_items=len(deals))
            files_by_deal = crm.attachments_bulk([d["id"] for d in deals])

            flagged: dict[str, dict] = {}
            checked: set[str] = set()
            errors = 0
            for d in deals:
                files = files_by_deal.get(d["id"])
                if files is None:
                    errors += 1  # unknown — neither flag it nor mark it fixed
                    continue
                checked.add(d["id"])
                age = age_days(d.get("Created_Time", ""), now)
                issue = ""
                if not files and age >= NO_FILES_MIN_AGE:
                    issue = wbk.ISSUE_NO_FILES
                elif files and age >= NO_REG_MIN_AGE and reg_expected(d.get("Deal_Name", "")) \
                        and not has_reg(files):
                    issue = wbk.ISSUE_NO_REG
                if not issue:
                    continue
                vin = (d.get("VIN_Number1") or "").strip() or (d.get("Deal_Name", "").rsplit(" - ", 1)[-1])
                flagged[d["id"]] = {
                    "Deal ID": d["id"],
                    "Deal Name": d.get("Deal_Name", ""),
                    "VIN": vin,
                    "Account": (d.get("Account_Name") or {}).get("name", ""),
                    "Deal Owner": (d.get("Owner") or {}).get("name", ""),
                    "Created": (d.get("Created_Time") or "")[:10],
                    "Age (days)": str(age),
                    "Issue": issue,
                    "Files on deal": ", ".join(f.get("File_Name", "") for f in files)[:250],
                    "WorkDrive Folder": d.get("zohoworkdriveforcrm__Workdrive_Folder_URL") or "",
                }

            if errors > max(25, len(deals) // 20):
                raise RuntimeError(f"{errors} of {len(deals)} attachment lookups failed — not refreshing tracker")

            target = wbk.WorkDriveFile(
                auth,
                parent_id=os.getenv("MISSING_FILES_WORKDRIVE_PARENT_ID", "").strip(),
                filename=os.getenv("MISSING_FILES_WORKDRIVE_FILENAME", "Missing Deal Files - Cleanup Tracker.xlsx"),
                file_id=os.getenv("MISSING_FILES_WORKDRIVE_FILE_ID", "").strip(),
            )
            existing = wbk.read_existing(target.download())
            rows = wbk.merge(existing, flagged, checked, today)
            data = wbk.build(rows, refreshed=datetime.now().strftime("%Y-%m-%d %I:%M %p"), days=days)

            n_open = sum(1 for r in rows if r.get("Auto Status") == "Open")
            n_nofiles = sum(1 for r in rows if r.get("Auto Status") == "Open" and r.get("Issue") == wbk.ISSUE_NO_FILES)
            n_fixed_now = sum(1 for r in rows if r.get("Auto Status") == f"Fixed ✓ {today}")
            n_new = sum(1 for did in flagged if did not in existing)

            if dry_run:
                path = self.ctx.config.project_root / "data" / "missing_files_preview.xlsx"
                path.write_bytes(data)
                dest = str(path)
            else:
                if not target.parent_id:
                    raise RuntimeError("MISSING_FILES_WORKDRIVE_PARENT_ID is not set")
                dest = target.upload(data)

            summary = {
                "status": "completed", "dry_run": dry_run, "deals_checked": len(checked),
                "lookup_errors": errors, "open": n_open, "open_no_files": n_nofiles,
                "open_no_reg": n_open - n_nofiles, "new_this_run": n_new,
                "fixed_this_run": n_fixed_now, "output": dest,
                "duration_s": int(time.time() - t0),
            }
            self._last = summary
            self.ctx.metrics.update_run_counts(run_id, processed=len(deals), succeeded=len(checked), failed=errors)
            self.ctx.metrics.complete_run(run_id, "completed", None)
            logger.info("missing_files done: %s", summary)
            if not dry_run:
                self.ctx.notifications._send(
                    "📂 <b>Missing Deal Files tracker refreshed</b>\n"
                    f"Open: {n_open} ({n_nofiles} no files, {n_open - n_nofiles} no reg)\n"
                    f"New this week: {n_new} · Fixed this week: {n_fixed_now}\n"
                    f"Deals checked: {len(checked)} (last {days} days)"
                    + (f"\n⚠️ {errors} attachment lookups failed" if errors else "")
                )
            return summary
        except Exception as exc:
            self.ctx.metrics.complete_run(run_id, "failed", {"crash": str(exc)})
            raise
