"""CRM reads for the Missing Deal Files tracker (read-only — this module never writes to CRM).

Uses the Search API, not COQL: the token this module runs on (borrowed from
workdrive-renamer while the hub's own Zoho client is dead) has no COQL scope.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

from src.core.logger import get_logger

logger = get_logger("hub.modules.missing_files.crm")

EXCLUDED_STAGES = {"Closed Lost", "Closed-Lost to Competition", "Expired"}
DEAL_FIELDS = (
    "Deal_Name,Stage,Created_Time,VIN_Number1,Owner,Account_Name,"
    "zohoworkdriveforcrm__Workdrive_Folder_URL"
)
# The Search API returns at most 2,000 records per criteria; a 3-day window
# stays far below that (~60-80 deals/day).
WINDOW_DAYS = 3


class MissingFilesCRM:
    def __init__(self, zoho_auth: Any, api_domain: str) -> None:
        self.auth = zoho_auth
        self.base = api_domain.rstrip("/") + "/crm/v8"

    def _search_window(self, start: date, end: date) -> list[dict]:
        rows: list[dict] = []
        page = 1
        criteria = f"(Created_Time:between:{start}T00:00:00-08:00,{end}T00:00:00-08:00)"
        while True:
            resp = self.auth.make_request(
                "GET",
                f"{self.base}/Deals/search",
                params={"criteria": criteria, "fields": DEAL_FIELDS, "per_page": 200, "page": page},
            )
            if resp.status_code == 204:
                break
            if resp.status_code >= 400:
                # Fail loudly: a silently short deal list would hide problem deals.
                raise RuntimeError(f"Deal search {start}..{end} failed {resp.status_code}: {resp.text[:300]}")
            body = resp.json()
            rows.extend(body.get("data", []))
            if not body.get("info", {}).get("more_records"):
                break
            page += 1
            if page > 10:
                raise RuntimeError(f"Deal search {start}..{end} hit the 2,000-record cap; shrink WINDOW_DAYS")
        return rows

    def deals_created_since(self, days: int) -> list[dict]:
        """Deals created in the last `days` days, excluding lost/expired stages."""
        out: dict[str, dict] = {}
        start = date.today() - timedelta(days=days)
        stop = date.today() + timedelta(days=1)
        while start < stop:
            end = min(start + timedelta(days=WINDOW_DAYS), stop)
            for d in self._search_window(start, end):
                out[d["id"]] = d  # windows share boundary instants — dedupe by id
            start = end
        deals = [d for d in out.values() if d.get("Stage") not in EXCLUDED_STAGES]
        logger.info("Fetched %d deals (%d after excluding lost/expired) for the last %d days",
                    len(out), len(deals), days)
        return deals

    def attachments(self, deal_id: str) -> list[dict] | None:
        """File list for a deal; None when the call failed (a failure is never treated as 'no files')."""
        resp = self.auth.make_request(
            "GET",
            f"{self.base}/Deals/{deal_id}/Attachments",
            params={"fields": "File_Name,Created_Time", "per_page": 200},
        )
        if resp.status_code == 204:
            return []
        if resp.status_code >= 400:
            logger.warning("attachments %s failed %d: %s", deal_id, resp.status_code, resp.text[:160])
            return None
        return resp.json().get("data", [])

    def attachments_bulk(self, deal_ids: list[str], workers: int = 4) -> dict[str, list[dict] | None]:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(self.attachments, deal_ids))
        return dict(zip(deal_ids, results))
