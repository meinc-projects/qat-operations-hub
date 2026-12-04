# Missing Deal Files — Red Flag list (2026-12-04)

Ops hub work (back-office pillar). Not DMVGuy: Uni decided on 2026-12-04 that this kind of
CRM paperwork monitoring is out of DMVGuy's scope. DMVGuy stays on Desk work.

## Why

Uni wanted the list of CRM DMV deals that are missing their paperwork, so staff can pull the
files from AVRS by hand (there is no AVRS file API). AVRS keeps registration cards for about
90 days, so the window is 90 days. **Heydy Oviedo** now owns this work.

### What was checked first

- **The old Zoho Analytics report is not reliable.** "DMV Services Missing Attachments" (pivot
  `2682230000000731169`, Zoho Books Analytics workspace, built Aug 2024) filters on a
  "Has Attachments" column. That column is not a CRM field. The Analytics sync works it out and
  it doesn't update when files are attached later. In a sample of 25 recent "No" deals, 16 had
  files. Another 10,357 deals have it blank and never show up. Don't use it.
- **The weekly `missing_files` module** (Fri 6 AM) already checks real CRM attachments, but its
  rules were looser (REG only for renewal/transfer-type deal names).

## Rules (Uni, 2026-12-04)

Deals created 7–90 days ago, not lost or expired. Checks go by attachment file name
(REG…, DMV Paperwork…, VV…, RDF… as named by workdrive-renamer, which was not changed).

| Service type | Required | Red flag |
|---|---|---|
| VIN Verification, VV Mobile | any 1 file | no files at all |
| Renewals: Reg Renewal (AVRS/IBC), Registration Renewal, Cox, FADV, Big Timin, Cruise America, Prestige | REG (DMV Paperwork nice to have, not required: the team doesn't need to keep it for simple renewals) | no REG |
| Title transfers: Title Transfer (AVRS/IBC), RAM, Dealer, TSOA, AZ Bus, Legal | REG **and** DMV Paperwork | either missing |
| Duplicate Title, Diligent Effort, Lien Sale | DMV Paperwork (these don't necessarily produce a REG) | no DMV Paperwork |
| Other DMV services (Suspended Reg, Release of Liability, NRL, Agency Error, NMVTIS, CTC, plates…) | any file | no files at all |
| 2290 IRS taxes, CARB account, MCP, EPN, Misc Service Fee, FADV Vehicle Report | — | skipped |

**A deal whose only files are RDFs is never a red flag.** DMV hasn't issued anything yet.

## What was built

- Script: `scripts/missing_files_redflags.py` (read-only toward CRM; reuses the
  `missing_files` module's CRM reader and its `MISSING_FILES_ZOHO_*` token).
- Run 2026-12-04: 3,728 deals checked, **1,025 red flags**. Breakdown: No files 624,
  No REG 216, No DMV Paperwork 182, No REG + No DMV Paperwork 3.
- WorkDrive: QAT team folder (`ryeue53dd25d42f484f9ba78b76981f5ba71a`) → new folder
  **Missing Deal Files** (`0eynfe7e1a0d0082348fba22b193983d736c1`) → native Zoho Sheet
  **Missing Deal Files - Red Flags** (`0eynf7980ba46d0df47d893aff801e70fcd9a`,
  https://sheet.zoho.com/sheet/open/0eynf7980ba46d0df47d893aff801e70fcd9a).
  Columns: VIN | Date Issued | Status (dropdown, default "Not Started"; also "Pending - Notes",
  "Completed") | What's Missing | Notes | Service | CRM Link.

### Native Zoho Sheet, not .xlsx (fixed same day, Uni's request)

The first upload went to WorkDrive as an `.xlsx`. Uni wanted a native Zoho Sheet, and the
Status dropdown didn't show in Zoho's xlsx view. Fix: import the script's .xlsx through the
**Zoho Sheet API**, which converts it to a native workbook and keeps the openpyxl data
validation (checked by downloading it back: `C2:C1526` list rule intact).

- Endpoint: `POST https://sheet.zoho.com/api/v2/upload?method=workbook.upload&workbook_name=…`
  (multipart `file`). `/api/v2/workbook/upload` returns "method not supported".
- Token: `ZOHO_CODEX_WORKDRIVE_REFRESH_TOKEN` (master.env, with `ZOHO_CLIENT_ID/SECRET`) is the
  only saved token with a ZohoSheet scope. The workbook lands in Uni's My Folder; move it with a
  WorkDrive `PATCH /files/{id}` setting `parent_id`.
- The Zoho MCP endpoint (monthly-tax-tracker config) has no data-validation tool and its
  `workbook.upload` rejects base64/WorkDrive-URL files, so it can't do this.
- **Correction (same day): the dropdown did NOT work in the Zoho Sheet UI**, even though the
  rule shows up when the sheet is downloaded as xlsx. Uni set it up by hand. Lesson: don't rely
  on xlsx data validation surviving into Zoho Sheet. There's no API for it either, so set
  dropdowns in the UI (Data → Data Validation → List).
- The old .xlsx (`0eynf599…`) was moved to WorkDrive trash. Ticket #25377's link was switched to
  the native sheet.
- Desk: Internal ticket #25377 (`561223000023133118`), assigned to Heydy Oviedo
  (`561223000022392001`); department set first, assignee in a separate PATCH.

## Not done / open

- One-time list. The weekly `missing_files` module still uses its older, looser rules. If
  this list should refresh every week, move these rules into the module and point it at this
  sheet. Its merge-by-Deal-ID logic keeps staff columns.
- The `missing_files` module itself (and `run_qat-missing-files.bat`) is still uncommitted in
  this repo (it predates this work).
