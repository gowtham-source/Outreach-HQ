"""
Google Sheet enrichment using the reverse-engineered ContactOut extension flow.

- Uses session cookies (cookies.json) instead of the official API token.
- Fires a /api/statistics/engage ping before each profile (camouflage).
- Calls /api/v5/profiles/reveal (emails) then /api/find/phone (phone).
- Splits emails by type into Personal (I) and Work (J); writes phone to D.
- Saves progress.json so the next run resumes where it stopped.
- Stops cleanly when phone credits hit 0.
"""

import json
import os
import re
import time
import random
from urllib.parse import unquote

import requests
import gspread
from google.oauth2.service_account import Credentials


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
SERVICE_ACCOUNT_FILE = "virtual-pyschologist-385612-19e638352046.json"
SPREADSHEET_ID = "1PaRJNUbkiEyZkz8qLuZ3GNTVi2RTszV2EvoFDz0RYi0"
SHEET_NAME = "Sheet60"
COOKIES_FILE = "cookies.json"
PROGRESS_FILE = "progress.json"

START_ROW = 4
MAX_ROWS = 500
MAX_WORKERS = 1                # sequential to avoid Google Sheets quota and maintain order
MIN_CREDIT_THRESHOLD = 1       # stop when phone credits drop below this

# Sheet column mapping
NAME_COL = 1           # A
LINKEDIN_COL = 5       # E
PHONE_COL = 4          # D
PERSONAL_EMAIL_COL = 9 # I
WORK_EMAIL_COL = 10    # J

# Extension identity (from HAR — looks like a real install)
EXT_VERSION = "5.6.18"
USER_ID = 690923
EXT_UUID = "90827724-fb31-4a39-9e30-f4b0e565613d"
EXT_APP_HASH = "b09ca2709259e32d8159f7caff9eb4092172d6f0"

BASE_URL = "https://contactout.com"
REVEAL_URL = f"{BASE_URL}/api/v5/profiles/reveal"
PHONE_URL = f"{BASE_URL}/api/find/phone"
ENGAGE_URL = f"{BASE_URL}/api/statistics/engage"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/148.0.0.0 Safari/537.36"
)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


# ---------------------------------------------------------------------------
# Cookie / session
# ---------------------------------------------------------------------------
def load_cookies():
    if not os.path.exists(COOKIES_FILE):
        raise RuntimeError(f"{COOKIES_FILE} not found. See COOKIES_HOWTO.md.")
    with open(COOKIES_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {c["name"]: c["value"] for c in data}
    return data


def build_session(cookies: dict) -> requests.Session:
    s = requests.Session()
    cookie_values = {
        k: v for k, v in cookies.items()
        if k.lower() not in {"x-xsrf-token", "xsrf_token_header"}
    }
    if cookie_values:
        s.cookies.update(cookie_values)
    xsrf = unquote(
        cookies.get("x-xsrf-token")
        or cookies.get("X-XSRF-TOKEN")
        or cookies.get("xsrf_token_header")
        or cookies.get("XSRF-TOKEN", "")
    )
    s.headers.update({
        "accept": "application/json",
        "accept-encoding": "gzip, deflate, br, zstd",
        "accept-language": "en-US,en;q=0.9",
        "content-type": "application/json",
        "origin": BASE_URL,
        "priority": "u=1, i",
        "referer": (
            f"{BASE_URL}/extension/app/?source=popup"
            f"&uuid={EXT_UUID}&v={EXT_APP_HASH}"
        ),
        "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "sec-fetch-storage-access": "active",
        "user-agent": USER_AGENT,
    })
    if xsrf:
        s.headers["x-xsrf-token"] = xsrf
    return s


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------
def load_progress() -> int:
    if not os.path.exists(PROGRESS_FILE):
        return START_ROW - 1
    try:
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("last_processed_row", START_ROW - 1)
    except Exception:
        return START_ROW - 1


def save_progress(row: int):
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_processed_row": row}, f)


# ---------------------------------------------------------------------------
# ContactOut API
# ---------------------------------------------------------------------------
def li_vanity(url: str) -> str:
    m = re.search(r"linkedin\.com/(?:in|pub)/([^/?#]+)", url)
    return m.group(1) if m else ""


def fake_engage(session: requests.Session) -> bool:
    body = {
        "type": "click_save_profile_button",
        "description": "LinkedIn Regular Profile",
        "uuid": EXT_UUID,
        "version": EXT_VERSION,
        "user": USER_ID,
    }
    try:
        return session.post(ENGAGE_URL, json=body, timeout=15).status_code == 200
    except Exception:
        return False


def reveal(session: requests.Session, profile_url: str, full_name: str) -> dict:
    body = {
        "profile_url": profile_url,
        "headline": "",
        "location": "",
        "companies": [],
        "past_companies": [],
        "member_id": None,
        "full_name": full_name,
        "li_vanity": li_vanity(profile_url),
        "profile_type": "regular",
        "verify_job_id": None,
        "uuid": EXT_UUID,
        "version": EXT_VERSION,
        "user": USER_ID,
    }
    for attempt in range(3):
        try:
            r = session.post(REVEAL_URL, json=body, headers={"x-reveal-source": "11"}, timeout=30)
            try:
                return {"http": r.status_code, **r.json()}
            except Exception:
                return {"http": r.status_code, "status": 0, "raw": r.text}
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            if attempt < 2:
                wait_time = (attempt + 1) * 2
                print(f"  Connection error (attempt {attempt + 1}/3), retrying in {wait_time}s...")
                time.sleep(wait_time)
            else:
                return {"http": None, "status": None, "error": str(e)}
        except Exception as e:
            return {"http": None, "status": None, "error": str(e)}


def find_phone(session: requests.Session, profile_url: str, full_name: str) -> dict:
    body = {
        "liVanity": li_vanity(profile_url),
        "memberId": 0,
        "profileType": "regular",
        "fullName": full_name,
        "companies": [],
        "uuid": EXT_UUID,
        "version": EXT_VERSION,
        "user": USER_ID,
    }
    headers = {"x-disable-message": "0", "x-reveal-source": "11"}
    for attempt in range(3):
        try:
            r = session.post(PHONE_URL, json=body, headers=headers, timeout=30)
            try:
                return {"http": r.status_code, **r.json()}
            except Exception:
                return {"http": r.status_code, "status": 0, "raw": r.text}
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            if attempt < 2:
                wait_time = (attempt + 1) * 2
                print(f"  Connection error (attempt {attempt + 1}/3), retrying in {wait_time}s...")
                time.sleep(wait_time)
            else:
                return {"http": None, "status": None, "error": str(e)}
        except Exception as e:
            return {"http": None, "status": None, "error": str(e)}


def parse_emails(reveal_resp: dict):
    """Return (personal_email, work_email) from reveal response."""
    profile = reveal_resp.get("profile") or {}
    emails = profile.get("emails") or []
    personal, work = "None", "None"
    for e in emails:
        val = e.get("value")
        if not val:
            continue
        # type 1 = work, type 2 = personal (from HAR sample)
        if e.get("type") == 2 and personal == "None":
            personal = val
        elif e.get("type") == 1 and work == "None":
            work = val
    return personal, work


# ---------------------------------------------------------------------------
# Sheet
# ---------------------------------------------------------------------------
def get_worksheet():
    creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=SCOPES)
    return gspread.authorize(creds).open_by_key(SPREADSHEET_ID).worksheet(SHEET_NAME)


def update_row_with_retry(worksheet, row, phone, personal, work, max_retries=10):
    """Update all 3 cells in a row with exponential backoff retry for quota errors."""
    for attempt in range(max_retries):
        try:
            # Use batch_update to update all 3 cells in one API call
            worksheet.batch_update([{
                "range": worksheet.cell(row, PHONE_COL).address,
                "values": [[phone]]
            }, {
                "range": worksheet.cell(row, PERSONAL_EMAIL_COL).address,
                "values": [[personal]]
            }, {
                "range": worksheet.cell(row, WORK_EMAIL_COL).address,
                "values": [[work]]
            }])
            return True
        except gspread.exceptions.APIError as e:
            if "429" in str(e) and attempt < max_retries - 1:
                wait_time = min(5 * (attempt + 1), 120)  # linear backoff, max 120s
                print(f"  [Row {row}] Quota error (attempt {attempt + 1}/{max_retries}), waiting {wait_time}s...")
                time.sleep(wait_time)
            else:
                raise


def clean_sheet_columns(worksheet, start_row, end_row):
    """Clear phone, personal email, and work email columns for the given row range."""
    print(f"Cleaning columns D, I, J for rows {start_row}..{end_row}...")
    try:
        # Use batch update to clear all rows at once
        ranges = []
        for row in range(start_row, end_row + 1):
            ranges.append({
                "range": worksheet.cell(row, PHONE_COL).address,
                "values": [[""]]
            })
            ranges.append({
                "range": worksheet.cell(row, PERSONAL_EMAIL_COL).address,
                "values": [[""]]
            })
            ranges.append({
                "range": worksheet.cell(row, WORK_EMAIL_COL).address,
                "values": [[""]]
            })
        worksheet.batch_update(ranges)
        print(f"Cleaned {end_row - start_row + 1} rows.")
    except Exception as e:
        print(f"Error cleaning sheet: {e}")
        print("Continuing without cleaning...")


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
def process_row(row_num: int, full_name: str, linkedin_url: str,
                session: requests.Session, worksheet) -> dict:
    url = (linkedin_url or "").strip()
    name = (full_name or "").strip()

    if not url or "linkedin.com/in/" not in url and "linkedin.com/pub/" not in url:
        update_row_with_retry(worksheet, row_num, "None", "None", "None")
        return {"row": row_num, "status": "skipped", "reason": "invalid url"}

    # Camouflage ping (best-effort)
    fake_engage(session)
    time.sleep(random.uniform(0.2, 0.5))

    rv = reveal(session, url, name)
    if rv.get("http") in (401, 419):
        return {"row": row_num, "status": "auth_failed", "raw": rv}
    if rv.get("http") == 402 or rv.get("status") == 402:
        return {"row": row_num, "status": "credit_exhausted", "raw": rv}

    personal, work = parse_emails(rv)
    user_credits = rv.get("userCredits") or {}
    phone_credits = user_credits.get("phone", 0)

    # If userCredits is empty, assume unlimited credits
    has_unlimited_credits = not user_credits or phone_credits == 0

    phone = "None"
    # Always try phone lookup if unlimited credits or if we have credits left
    if has_unlimited_credits or phone_credits > MIN_CREDIT_THRESHOLD:
        time.sleep(random.uniform(0.4, 1.0))
        ph = find_phone(session, url, name)
        if ph.get("http") in (401, 419):
            return {"row": row_num, "status": "auth_failed", "raw": ph}
        if ph.get("http") == 402 or ph.get("status") == 402:
            # Out of phone credits but emails may still work
            phone = "None"
        else:
            ph_list = ph.get("phones") or []
            if ph_list:
                phone = ph_list[0]
            elif (ph.get("phone") or {}).get("value"):
                phone = ph["phone"]["value"]
            phone_credits = (ph.get("userCredits") or {}).get("phone", phone_credits)

    update_row_with_retry(worksheet, row_num, phone, personal, work)

    return {
        "row": row_num,
        "status": "ok",
        "phone": phone,
        "personal": personal,
        "work": work,
        "phone_credits": phone_credits,
        "unlimited_credits": has_unlimited_credits,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(clean_first=False):
    print("Loading cookies...")
    cookies = load_cookies()
    session = build_session(cookies)

    print("Connecting to Google Sheet...")
    worksheet = get_worksheet()

    # Ensure work_email header (column J)
    if not (worksheet.cell(1, WORK_EMAIL_COL).value or "").strip():
        worksheet.update_cell(1, WORK_EMAIL_COL, "work_email")

    last = load_progress()
    start = max(START_ROW, last + 1)
    end = START_ROW + MAX_ROWS - 1
    if start > end:
        print("All rows processed.")
        return

    # Clean columns if requested
    if clean_first:
        clean_sheet_columns(worksheet, start, end)
        # Reset progress since we're starting fresh
        if os.path.exists(PROGRESS_FILE):
            os.remove(PROGRESS_FILE)
        start = START_ROW

    print(f"Fetching column data (rows {start}..{end})...")
    all_data = worksheet.get_all_values()
    rows = []
    for r in range(start, end + 1):
        if r - 1 >= len(all_data):
            break
        row_vals = all_data[r - 1]
        name = row_vals[NAME_COL - 1] if len(row_vals) >= NAME_COL else ""
        url = row_vals[LINKEDIN_COL - 1] if len(row_vals) >= LINKEDIN_COL else ""
        rows.append((r, name, url))

    print(f"Processing {len(rows)} rows sequentially...")
    processed = skipped = 0
    stop_reason = None

    for row_num, full_name, linkedin_url in rows:
        res = process_row(row_num, full_name, linkedin_url, session, worksheet)
        status = res["status"]

        if status == "ok":
            processed += 1
            save_progress(row_num)
            print(f"Row {row_num}: phone={res['phone']} | personal={res['personal']} "
                  f"| work={res['work']} | phone_cr_left={res['phone_credits']}")
            # Only stop if credits are exhausted AND not unlimited
            if not res.get("unlimited_credits", False) and res["phone_credits"] <= MIN_CREDIT_THRESHOLD:
                stop_reason = "phone_credits_exhausted"
                print(f"\n!!! Phone credits exhausted at row {row_num}. Stopping. !!!")
                break
            # Add delay to avoid Google Sheets API quota limit (100 requests/min)
            time.sleep(0.7)
        elif status == "credit_exhausted":
            stop_reason = "credit_exhausted"
            print(f"\n!!! API reported credits exhausted at row {row_num}. Stopping. !!!")
            print(f"Raw: {res.get('raw')}")
            break
        elif status == "auth_failed":
            stop_reason = "auth_failed"
            print(f"\n!!! Auth failed at row {row_num}. Refresh cookies.json. !!!")
            print(f"Raw: {res.get('raw')}")
            break
        else:
            skipped += 1
            print(f"Row {row_num}: skipped ({res.get('reason')})")

    print(f"\nDone. processed={processed} skipped={skipped} stop_reason={stop_reason}")
    if stop_reason is None:
        # finished cleanly
        if os.path.exists(PROGRESS_FILE):
            os.remove(PROGRESS_FILE)
            print("Progress file cleared.")


if __name__ == "__main__":
    import sys
    clean = "--clean" in sys.argv or "-c" in sys.argv
    main(clean_first=clean)
