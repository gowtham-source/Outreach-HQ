"""Founder outreach pipeline — cold-DM decision-makers with persona-tuned pitches.

Channels:
  - Email (preferred):  4-5 line Hook → Bridge → Proof → Ask
  - LinkedIn note (fallback when no email): ≤300 chars, opens with them

Flow for each S/A-tier job:
  1. Extract company from JD
  2. Check DB cache for prior company research (avoid repeat Apify calls)
  3. If not cached: pull company data from jb_scraped_companies or scrape via Apify
  4. Find decision-makers at the company (founder → CTO → HR → ...)
     from jb_scraped_people or via Apify
  5. Classify persona (founder | cto | hr | other)
  6. Reveal email via ContactOut
     6a. If email found → generate cold email, send via Gmail SMTP
     6b. If no email   → generate 300-char LinkedIn note, store for manual send
  7. Log to jb_outreach_emails / jb_linkedin_notes
"""

import json
import os
import smtplib
import sys
import time
import random
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formatdate, make_msgid
from datetime import datetime
from pathlib import Path
from typing import Optional

import google.genai as genai

from . import db
from .knowledgebase import get_all_knowledge

# ContactOut helpers (import from the existing module, skip gsheet parts)
CONTACTOUT_DIR = Path(__file__).resolve().parent.parent / "contact_out_api"

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "outreach"

# Message-Id domain used for our outbound mail — reply_tracker greps on this
MSGID_DOMAIN = "gowtham-outreach.local"

# Title priority for decision-maker targeting (highest first).
# Grouped into personas — each group has its own pitch template.
PERSONA_FOUNDER = [
    "founder", "co-founder", "cofounder", "ceo",
]
PERSONA_CTO = [
    "cto", "chief technology officer", "chief ai officer",
    "vp engineering", "vp of engineering",
    "head of engineering", "head of ai", "head of ml",
    "director of engineering", "engineering manager",
    "principal engineer", "staff engineer", "lead engineer",
]
PERSONA_HR = [
    "head of hr", "hr director", "talent acquisition",
    "technical recruiter", "recruiter", "people partner",
    "talent partner",
]

TITLE_PRIORITY = PERSONA_FOUNDER + PERSONA_CTO + PERSONA_HR


def _classify_persona(person: dict) -> str:
    """Classify a person into founder | cto | hr | other based on their title."""
    title = (person.get("current_position") or person.get("headline") or "").lower()
    for t in PERSONA_FOUNDER:
        if t in title:
            return "founder"
    for t in PERSONA_CTO:
        if t in title:
            return "cto"
    for t in PERSONA_HR:
        if t in title:
            return "hr"
    return "other"


# ─────────────────────────────────────────────────────────────────────
# ContactOut Integration
# ─────────────────────────────────────────────────────────────────────

def _import_contactout():
    """Import ContactOut module, mocking gspread/google.oauth2 to avoid dependency."""
    import types
    if "gspread" not in sys.modules:
        sys.modules["gspread"] = types.ModuleType("gspread")
    if "google.oauth2" not in sys.modules:
        google_mod = types.ModuleType("google")
        google_mod.oauth2 = types.ModuleType("google.oauth2")  # type: ignore
        google_mod.oauth2.service_account = types.ModuleType("google.oauth2.service_account")  # type: ignore
        google_mod.oauth2.service_account.Credentials = type("Credentials", (), {})  # type: ignore
        sys.modules["google"] = google_mod
        sys.modules["google.oauth2"] = google_mod.oauth2
        sys.modules["google.oauth2.service_account"] = google_mod.oauth2.service_account

    sys.path.insert(0, str(CONTACTOUT_DIR))
    import main_extension
    sys.path.pop(0)
    return main_extension


def _load_contactout_session():
    """Build a ContactOut session from cookies.json."""
    cookies_file = CONTACTOUT_DIR / "cookies.json"
    if not cookies_file.exists():
        raise RuntimeError(
            f"ContactOut cookies not found at {cookies_file}. "
            "See contact_out_api/COOKIES_HOWTO.md"
        )

    with open(cookies_file, "r", encoding="utf-8") as f:
        cookies = json.load(f)

    co = _import_contactout()
    session = co.build_session(cookies if isinstance(cookies, dict) else {c["name"]: c["value"] for c in cookies})
    return session


def _reveal_email(session, linkedin_url: str, full_name: str) -> dict:
    """Reveal emails for a LinkedIn profile via ContactOut."""
    co = _import_contactout()

    co.fake_engage(session)
    time.sleep(random.uniform(0.3, 0.7))

    rv = co.reveal(session, linkedin_url, full_name)

    if rv.get("http") in (401, 419):
        return {"status": "auth_failed", "raw": rv}
    if rv.get("http") == 402 or rv.get("status") == 402:
        return {"status": "credit_exhausted", "raw": rv}

    personal, work = co.parse_emails(rv)
    return {
        "status": "ok",
        "personal_email": personal if personal != "None" else None,
        "work_email": work if work != "None" else None,
        "raw": rv,
    }


# ─────────────────────────────────────────────────────────────────────
# Company Research (with DB caching)
# ─────────────────────────────────────────────────────────────────────

def _get_cached_research(company_linkedin_url: str) -> Optional[dict]:
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT company_name, website, product_summary, tech_stack,
                          pain_points, raw_company_data
                   FROM jb_company_research_cache
                   WHERE company_linkedin_url = %s""",
                (company_linkedin_url.split("?")[0].rstrip("/"),),
            )
            row = cur.fetchone()
            if row:
                cols = [d[0] for d in cur.description]
                return dict(zip(cols, row))
    finally:
        conn.close()
    return None


def _get_company_from_db(company_linkedin_url: str) -> Optional[dict]:
    url = company_linkedin_url.split("?")[0].rstrip("/")
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT name, description, tagline, industry, company_type,
                          company_size, employee_count, founded_year,
                          headquarters, website, specialties, raw_data
                   FROM jb_scraped_companies
                   WHERE linkedin_url = %s""",
                (url,),
            )
            row = cur.fetchone()
            if row:
                cols = [d[0] for d in cur.description]
                return dict(zip(cols, row))
    finally:
        conn.close()
    return None


def _scrape_company_if_needed(company_linkedin_url: str) -> Optional[dict]:
    existing = _get_company_from_db(company_linkedin_url)
    if existing:
        return existing

    try:
        from .data_sources.linkedin_companies import scrape_linkedin_companies
        results = scrape_linkedin_companies(company_urls=[company_linkedin_url])
        if results:
            return _get_company_from_db(company_linkedin_url)
    except Exception as e:
        print(f"  ⚠️  Apify company scrape failed: {e}")
    return None


def _research_company(model: genai.Client, company_data: dict, job: dict) -> dict:
    """Use Gemini to analyse company background, product, and pitch angles."""
    company_name = company_data.get("name") or job.get("company_name", "Unknown")
    description = company_data.get("description") or ""
    tagline = company_data.get("tagline") or ""
    industry = company_data.get("industry") or ""
    specialties = company_data.get("specialties") or "[]"
    if isinstance(specialties, str):
        try:
            specialties = json.loads(specialties)
        except Exception:
            specialties = [specialties]
    website = company_data.get("website") or ""
    employee_count = company_data.get("employee_count") or ""
    founded = company_data.get("founded_year") or ""

    jd_text = job.get("description") or job.get("descriptionText") or ""

    prompt = f"""Analyse this company and provide a structured research brief.

COMPANY: {company_name}
WEBSITE: {website}
INDUSTRY: {industry}
TAGLINE: {tagline}
FOUNDED: {founded}
SIZE: {employee_count} employees
SPECIALTIES: {', '.join(specialties) if isinstance(specialties, list) else specialties}

DESCRIPTION:
{description[:2000]}

JOB POSTING (they're hiring for this role):
{jd_text[:1500]}

Respond in this exact JSON format:
{{
  "product_summary": "2-3 sentences: what the company builds, who their customers are, what problem they solve",
  "tech_stack": "comma-separated list of technologies they likely use based on JD + description",
  "pain_points": "2-3 specific technical challenges or gaps where an AI/ML engineer could add value",
  "growth_stage": "startup / scaleup / enterprise",
  "key_differentiator": "what makes this company unique in their market",
  "specific_observation": "one concrete, specific thing they're doing/building/hiring for — used to open the cold message"
}}

Be factual. Only state what you can infer from the data provided."""

    response = model.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    text = response.text.strip()

    try:
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        return json.loads(text)
    except json.JSONDecodeError:
        return {
            "product_summary": text[:500],
            "tech_stack": "",
            "pain_points": "",
            "growth_stage": "unknown",
            "key_differentiator": "",
            "specific_observation": "",
        }


def _cache_research(company_linkedin_url: str, company_name: str,
                    website: str, research: dict, raw_data: dict):
    url = company_linkedin_url.split("?")[0].rstrip("/")
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO jb_company_research_cache
                           (company_linkedin_url, company_name, website,
                            product_summary, tech_stack, pain_points, raw_company_data)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (company_linkedin_url) DO UPDATE SET
                           product_summary = EXCLUDED.product_summary,
                           tech_stack = EXCLUDED.tech_stack,
                           pain_points = EXCLUDED.pain_points,
                           researched_at = NOW()""",
                    (url, company_name, website,
                     research.get("product_summary", ""),
                     research.get("tech_stack", ""),
                     research.get("pain_points", ""),
                     json.dumps(raw_data)),
                )
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────
# People Lookup (from DB, by title priority)
# ─────────────────────────────────────────────────────────────────────

def _find_decision_makers(company_name: str) -> list[dict]:
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT full_name, headline, linkedin_url, current_company,
                          current_position, email, location
                   FROM jb_scraped_people
                   WHERE LOWER(current_company) LIKE %s
                   ORDER BY full_name""",
                (f"%{company_name.lower()}%",),
            )
            cols = [d[0] for d in cur.description]
            people = [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()

    if not people:
        return []

    def _title_rank(person: dict) -> int:
        title = (person.get("current_position") or person.get("headline") or "").lower()
        for i, t in enumerate(TITLE_PRIORITY):
            if t in title:
                return i
        return -1

    filtered = [p for p in people if _title_rank(p) >= 0]
    filtered.sort(key=_title_rank)
    return filtered


def _search_people_for_company(company_name: str, company_url: str) -> list[dict]:
    """Fallback: use Apify to search for decision-makers at a specific company."""
    try:
        from apify_client import ApifyClient
        token = os.getenv("APIFY_TOKEN")
        if not token:
            return []

        client = ApifyClient(token)
        search_titles = ["Founder", "Co-Founder", "CEO", "CTO", "VP Engineering"]

        run_input = {
            "currentJobTitles": search_titles,
            "currentCompanies": [company_name],
            "startPage": 1,
            "takePages": 1,
            "profileScraperMode": "Full + email search",
        }

        print(f"  🔍 Searching Apify for people at {company_name}...")
        run = client.actor("harvestapi/linkedin-profile-search").call(run_input=run_input)
        dataset_id = (
            run.get("defaultDatasetId") if isinstance(run, dict)
            else getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId", None)
        )
        items = list(client.dataset(dataset_id).iterate_items())

        if not items:
            print(f"  ℹ️  No people found via Apify for {company_name}")
            return []

        print(f"  ✅ Found {len(items)} people via Apify")

        enriched = []
        for item in items:
            entry = dict(item)
            entry["_search_title"] = "outreach_search"
            entry["_search_location"] = ""
            entry["_location_priority"] = 0
            entry["_scraped_at"] = datetime.now().isoformat()
            enriched.append(entry)

        try:
            db.upsert_people(enriched)
        except Exception as e:
            print(f"  ⚠️  Failed to save people to DB: {e}")

        people = []
        for item in items:
            people.append({
                "full_name": item.get("fullName") or item.get("name") or "",
                "headline": item.get("headline") or "",
                "linkedin_url": item.get("profileUrl") or item.get("linkedinUrl") or item.get("url") or "",
                "current_company": item.get("currentCompanyName") or item.get("company") or "",
                "current_position": item.get("title") or item.get("currentTitle") or "",
                "email": item.get("email"),
                "location": item.get("location") or "",
            })

        def _title_rank(person: dict) -> int:
            title = (person.get("current_position") or person.get("headline") or "").lower()
            for i, t in enumerate(TITLE_PRIORITY):
                if t in title:
                    return i
            return -1

        filtered = [p for p in people if _title_rank(p) >= 0]
        filtered.sort(key=_title_rank)
        return filtered

    except Exception as e:
        print(f"  ⚠️  People search failed: {e}")
        return []


# ─────────────────────────────────────────────────────────────────────
# Candidate context — built once per run
# ─────────────────────────────────────────────────────────────────────

def _build_candidate_context(kb: dict) -> dict:
    """Extract the structured snippets used in every message — kept short and factual."""
    profile = kb.get("profile", {}).get("personal", {})
    current_roles = kb.get("profile", {}).get("current_roles", [])
    projects = kb.get("projects_and_research", {}).get("projects", [])

    # Active production / open-source projects only
    flagship = [
        p for p in projects
        if p.get("type") in ("production", "open_source")
    ]

    # Companies actively worked at (deduped)
    companies_now = []
    for r in current_roles:
        if r.get("current") and r.get("company") and r["company"] not in companies_now:
            companies_now.append(r["company"])

    return {
        "name": profile.get("full_name", "Gowtham M"),
        "linkedin": profile.get("linkedin", "linkedin.com/in/gowtham-ai"),
        "headline": profile.get("linkedin_headline", ""),
        "current_companies": companies_now,
        "current_roles_str": ", ".join(
            f"{r.get('title')} @ {r.get('company')}"
            for r in current_roles if r.get("current")
        ),
        "flagship_projects": flagship[:5],
        "mor_llm": next(
            (p for p in projects if "MoR" in p.get("name", "")),
            None,
        ),
    }


# ─────────────────────────────────────────────────────────────────────
# Cold Email Generator — short-form (Hook / Bridge / Proof / Ask)
# ─────────────────────────────────────────────────────────────────────

def _pick_subject_variant(index: int) -> str:
    """Rotate through A/B/C subject lines."""
    return ["A", "B", "C"][index % 3]


def _generate_cold_email(
    model: genai.Client,
    cand: dict,
    job: dict,
    research: dict,
    recipient: dict,
    persona: str,
    subject_variant: str,
) -> dict:
    """Generate a 4-5 line cold email.

    Returns {"subject", "body", "personalization", "pitch_summary"}.
    """
    recipient_name = recipient.get("full_name", "")
    recipient_first = recipient_name.split()[0] if recipient_name else "there"
    recipient_title = recipient.get("current_position") or recipient.get("headline") or ""
    company = job.get("company_name", "your company")
    job_title = job.get("title", "AI Engineer")

    # Per-persona personalization template hint
    persona_hint = {
        "founder": (
            "Open with a specific thing about THEIR product/stage/recent post. "
            "Frame your project as directly relevant to what they're building."
        ),
        "cto": (
            "Open with a specific technical challenge from their JD or stack. "
            "Reference one concrete system you built that handled the same problem."
        ),
        "hr": (
            "Acknowledge the experience-gap directly without apology. Be self-aware, "
            "not defensive. Mention you'd match better than years-of-experience suggests."
        ),
        "other": (
            "Open with one specific observation about the company. Reference one project "
            "of yours that maps cleanly onto their work."
        ),
    }[persona]

    flagship_str = "\n".join(
        f"  - {p['name']}: {p.get('description', '')[:140]}"
        for p in cand["flagship_projects"]
    )

    prompt = f"""You are writing a cold email from {cand['name']} to {recipient_first} ({recipient_name}, {recipient_title}, persona={persona}) at {company}.

═══ THE FORMULA — FOLLOW EXACTLY ═══
Hook    (1 line)   — make them feel seen, not sold to
Bridge  (1 line)   — why you, why them, why now
Proof   (1-2 lines)— one specific thing, not a list
Ask     (1 line)   — one small yes ("20 minutes?"), not a job offer

TOTAL: 4-5 lines in the body (plus greeting + sign-off). On mobile, longer = deleted.

═══ ABOUT THE CANDIDATE (use these facts ONLY) ═══
Name: {cand['name']}
Current roles: {cand['current_roles_str']}
Active companies (running production AI work at all of these simultaneously): {', '.join(cand['current_companies'])}
LinkedIn: {cand['linkedin']}

Flagship projects:
{flagship_str}

Last-month / recent signal: open-sourced an implementation of Google DeepMind's Mixture-of-Recursions (MoR-LLM) architecture — recursive parameter sharing + dynamic routing.

═══ ABOUT THE COMPANY ═══
Company: {company}
Product: {research.get('product_summary', '')}
Tech stack: {research.get('tech_stack', '')}
Pain points: {research.get('pain_points', '')}
Specific observation to hook on: {research.get('specific_observation', '')}
They're hiring for: {job_title}

═══ PERSONA RULES ({persona}) ═══
{persona_hint}

═══ SUBJECT LINE ═══
Variant: {subject_variant}
A → "Re: {job_title} at {company}" (looks like a reply thread — high open rate)
B → "MoR-LLM + {company}'s [their specific product/problem]"
C → "A thought on {company}'s [specific product/JD detail]"

Pick the template for variant {subject_variant} and fill the bracket with something concrete from the research.

═══ HARD RULES ═══
- Body length: 4-5 short lines. NEVER more.
- Tone: two engineers talking. Direct. Zero corporate fluff.
- NO "I'm writing to express interest"
- NO "I saw your job posting"
- NO listing all your skills
- NO generic flattery
- The Bridge line must reference a SPECIFIC thing about their product, not just praise
- The Proof line must cite ONE concrete system + a metric or a specific architecture
- The Ask must be small: "20 minutes?" or "worth a quick chat?"
- Sign-off: "— {cand['name']}\\n{cand['linkedin']}"

═══ OUTPUT ═══
Return EXACTLY this JSON:
{{
  "subject": "the subject line per variant {subject_variant}",
  "body": "Hi {recipient_first},\\n\\n[hook line]\\n\\n[bridge line]\\n\\n[proof, 1-2 lines]\\n\\n[ask line]\\n\\n— {cand['name']}\\n{cand['linkedin']}",
  "personalization": "the single observation/idea this email pivots on (one sentence)",
  "pitch_summary": "one-sentence summary of the unique value proposition"
}}"""

    response = model.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    text = response.text.strip()

    try:
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        out = json.loads(text)
        return out
    except json.JSONDecodeError:
        return {
            "subject": f"A thought on {company}",
            "body": text,
            "personalization": "auto-generated (parse-failed)",
            "pitch_summary": "auto-generated pitch",
        }


# ─────────────────────────────────────────────────────────────────────
# LinkedIn Note Generator — ≤300 chars
# ─────────────────────────────────────────────────────────────────────

def _generate_linkedin_note(
    model: genai.Client,
    cand: dict,
    job: dict,
    research: dict,
    recipient: dict,
    persona: str,
) -> dict:
    """Generate a ≤300-char LinkedIn connection note. Returns {note_text, personalization, pitch_summary}."""
    recipient_name = recipient.get("full_name", "")
    recipient_first = recipient_name.split()[0] if recipient_name else ""
    company = job.get("company_name", "")

    persona_hint = {
        "founder": "Reference their stage / what they're building. Pitch you as builder-grade.",
        "cto":     "Reference a specific technical thing from JD/stack. Pitch one matching system.",
        "hr":      "Acknowledge they're hiring. Be direct about matching the role.",
        "other":   "Open with their company. Pitch one matching project.",
    }[persona]

    prompt = f"""Write a LinkedIn connection note from {cand['name']} to {recipient_first or '[name]'} at {company}.

═══ HARD CONSTRAINT ═══
≤300 characters TOTAL. LinkedIn cuts off at 300. Count carefully.

═══ FORMULA ═══
Line 1: Their name + ONE specific observation about THEIR company
Line 2: Your strongest credibility signal (current + active + concrete)
Line 3: The smallest possible ask ("Worth a quick chat?")

═══ TEMPLATE (copy this shape, fill from research) ═══
"{recipient_first or '[name]'}, saw {company} is building [SPECIFIC THING FROM RESEARCH].
I open-sourced a DeepMind architecture last month while running 3 production AI systems
({', '.join(cand['current_companies'][:3])}). Worth a quick chat?"

═══ FACTS YOU CAN USE ═══
Candidate name: {cand['name']}
Active companies (running production work simultaneously): {', '.join(cand['current_companies'])}
Recent signal: open-sourced Google DeepMind's Mixture-of-Recursions (MoR-LLM) architecture last month
Flagship: {cand['flagship_projects'][0]['name'] if cand['flagship_projects'] else ''}

═══ COMPANY RESEARCH ═══
Product: {research.get('product_summary', '')[:300]}
Specific observation: {research.get('specific_observation', '')}
Pain points: {research.get('pain_points', '')[:200]}

═══ PERSONA ({persona}) ═══
{persona_hint}

═══ HARD RULES ═══
- Exactly ≤300 chars. Count.
- Open with THEM, not you.
- "Last month" or "currently" — signal active, not historical
- ONE concrete metric/system, not a list
- End with the smallest ask

Return EXACTLY this JSON:
{{
  "note_text": "the connection note (≤300 chars)",
  "personalization": "the specific observation about them this note opens with",
  "pitch_summary": "one-sentence value proposition"
}}"""

    response = model.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    text = response.text.strip()

    try:
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        out = json.loads(text)
        # Enforce 300-char cap defensively
        if len(out.get("note_text", "")) > 300:
            out["note_text"] = out["note_text"][:297].rstrip() + "..."
        return out
    except json.JSONDecodeError:
        fallback = f"{recipient_first or 'Hi'}, saw {company} is hiring. Currently running production AI at {', '.join(cand['current_companies'][:2])} + open-sourced DeepMind's MoR architecture last month. Worth a quick chat?"
        return {
            "note_text": fallback[:300],
            "personalization": f"hiring at {company}",
            "pitch_summary": "auto-fallback note",
        }


# ─────────────────────────────────────────────────────────────────────
# Email Sender (Gmail SMTP with App Password)
# ─────────────────────────────────────────────────────────────────────

def _send_email(
    to_email: str,
    to_name: str,
    subject: str,
    body: str,
    in_reply_to: Optional[str] = None,
    references: Optional[str] = None,
) -> dict:
    """Send via Gmail SMTP. Returns {status, message_id, error}.

    Generates an RFC-5322 Message-Id and sets it on the outbound mail so that
    reply_tracker.py can later match replies via the In-Reply-To header.
    """
    gmail_user = os.getenv("GMAIL_USER")
    gmail_app_password = os.getenv("GMAIL_APP_PASSWORD")

    if not gmail_user or not gmail_app_password:
        return {
            "status": "failed",
            "error": "GMAIL_USER and GMAIL_APP_PASSWORD must be set in .env",
            "message_id": None,
        }

    sender_name = os.getenv("GMAIL_FROM_NAME", "Gowtham M")
    message_id = make_msgid(domain=MSGID_DOMAIN)

    msg = MIMEMultipart("alternative")
    msg["From"] = f"{sender_name} <{gmail_user}>"
    msg["To"] = f"{to_name} <{to_email}>" if to_name else to_email
    msg["Subject"] = subject
    msg["Message-Id"] = message_id
    msg["Date"] = formatdate(localtime=True)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to

    msg.attach(MIMEText(body, "plain", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(gmail_user, gmail_app_password)
            server.send_message(msg)
        return {"status": "sent", "message_id": message_id, "error": None}
    except Exception as e:
        return {"status": "failed", "error": str(e), "message_id": message_id}


# ─────────────────────────────────────────────────────────────────────
# DB logging
# ─────────────────────────────────────────────────────────────────────

def _check_already_emailed(recipient_email: str, company_linkedin_url: str) -> bool:
    url = company_linkedin_url.split("?")[0].rstrip("/")
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT 1 FROM jb_outreach_emails
                   WHERE recipient_email = %s AND company_linkedin_url = %s""",
                (recipient_email, url),
            )
            return cur.fetchone() is not None
    finally:
        conn.close()


def _check_linkedin_note_exists(recipient_linkedin_url: str) -> bool:
    url = recipient_linkedin_url.split("?")[0].rstrip("/")
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM jb_linkedin_notes WHERE recipient_linkedin_url = %s",
                (url,),
            )
            return cur.fetchone() is not None
    finally:
        conn.close()


def _log_outreach_email(
    job_id: Optional[int],
    company_name: str,
    company_linkedin_url: str,
    recipient: dict,
    persona: str,
    email_addr: str,
    subject: str,
    body: str,
    pitch_summary: str,
    personalization: str,
    message_id: Optional[str],
    status: str,
    outreach_status: str,
    error: Optional[str] = None,
):
    url = (company_linkedin_url or "").split("?")[0].rstrip("/")
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO jb_outreach_emails
                           (job_id, company_name, company_linkedin_url,
                            recipient_name, recipient_title, recipient_linkedin_url,
                            recipient_email, recipient_persona,
                            email_subject, email_body,
                            pitch_summary, personalization,
                            channel, gmail_message_id,
                            status, outreach_status, error_message)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (recipient_email, company_linkedin_url) DO NOTHING""",
                    (job_id, company_name, url,
                     recipient.get("full_name"),
                     recipient.get("current_position") or recipient.get("headline"),
                     recipient.get("linkedin_url"),
                     email_addr, persona,
                     subject, body,
                     pitch_summary, personalization,
                     "email", message_id,
                     status, outreach_status, error),
                )
    finally:
        conn.close()


def _log_linkedin_note(
    job_id: Optional[int],
    company_name: str,
    company_linkedin_url: str,
    recipient: dict,
    persona: str,
    note_text: str,
    personalization: str,
    pitch_summary: str,
    status: str = "pending",
):
    url = (company_linkedin_url or "").split("?")[0].rstrip("/")
    li_url = (recipient.get("linkedin_url") or "").split("?")[0].rstrip("/")
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO jb_linkedin_notes
                           (job_id, company_name, company_linkedin_url,
                            recipient_name, recipient_title, recipient_linkedin_url,
                            recipient_persona, note_text,
                            personalization, pitch_summary, status)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (recipient_linkedin_url) DO UPDATE SET
                           note_text       = EXCLUDED.note_text,
                           personalization = EXCLUDED.personalization,
                           pitch_summary   = EXCLUDED.pitch_summary,
                           updated_at      = NOW()""",
                    (job_id, company_name, url,
                     recipient.get("full_name"),
                     recipient.get("current_position") or recipient.get("headline"),
                     li_url, persona, note_text,
                     personalization, pitch_summary, status),
                )
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────
# Main Orchestrator
# ─────────────────────────────────────────────────────────────────────

def run_outreach(
    jobs: list[dict],
    *,
    dry_run: bool = False,
    max_emails: int = 5,
    max_linkedin_notes: int = 20,
    channel: str = "both",   # email | linkedin | both
) -> list[dict]:
    """Run the outreach funnel for a list of qualifying jobs.

    For each job:
      - Resolve top decision-maker by persona (founder > CTO > HR)
      - If email findable → cold email
      - Else if channel allows LinkedIn → generate 300-char note, store in DB
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY must be set in .env")
    model = genai.Client(api_key=api_key)

    kb = get_all_knowledge()
    cand = _build_candidate_context(kb)

    co_session = None
    if channel in ("email", "both"):
        try:
            co_session = _load_contactout_session()
            print("  ✅ ContactOut session loaded")
        except Exception as e:
            print(f"  ⚠️  ContactOut not available: {e}")
            print("     Will only use emails already in DB. LinkedIn note fallback active.")

    results = []
    emails_sent = 0
    notes_logged = 0
    seen_companies: set[str] = set()

    for i, job in enumerate(jobs):
        if emails_sent >= max_emails and notes_logged >= max_linkedin_notes:
            print(f"\n  ℹ️  Quota reached (emails={emails_sent}, notes={notes_logged}). Stopping.")
            break

        company_name = job.get("company_name") or ""
        company_url = job.get("company_linkedin_url") or ""
        job_title = job.get("title") or ""
        job_id = job.get("id")

        if not company_name:
            continue

        dedup_key = (company_url or company_name).lower().strip().rstrip("/")
        if dedup_key in seen_companies:
            continue
        seen_companies.add(dedup_key)

        label = f"[{i+1}/{len(jobs)}] {job_title} @ {company_name}"
        print(f"\n{'─'*60}")
        print(f"📧 {label}")
        print(f"{'─'*60}")

        # Step 1: Company research (cached)
        print("  🔍 Researching company...")
        research = None
        company_data = None

        if company_url:
            cached = _get_cached_research(company_url)
            if cached:
                print("  ✅ Using cached research")
                research = cached
            else:
                company_data = _scrape_company_if_needed(company_url)
                if company_data:
                    print("  🤖 Generating company analysis...")
                    research = _research_company(model, company_data, job)
                    _cache_research(
                        company_url, company_name,
                        (company_data or {}).get("website", ""),
                        research, company_data or {},
                    )
                    print(f"  ✅ Research cached: {research.get('product_summary', '')[:80]}...")
                else:
                    print("  ⚠️  No company data — using JD only")
                    research = _research_company(model, {"name": company_name}, job)
                    if company_url:
                        _cache_research(company_url, company_name, "", research, {})

        if not research:
            research = _research_company(model, {"name": company_name}, job)

        # Step 2: Find decision-makers
        print("  👥 Finding decision-makers...")
        people = _find_decision_makers(company_name)
        if people:
            print(f"  ✅ Found {len(people)} people in DB")
        else:
            people = _search_people_for_company(company_name, company_url)
            if not people:
                print("  ℹ️  No people found for this company")
                results.append({
                    "job_id": job_id, "company": company_name,
                    "status": "skipped", "reason": "no_decision_maker_found",
                })
                continue

        # Step 3: Walk people in priority order, try email first then LinkedIn fallback
        chosen_email_person = None
        chosen_email = None
        chosen_linkedin_person = None  # first person with LI url, used for note fallback

        for person in people:
            email = person.get("email")
            li_url = person.get("linkedin_url") or ""
            name = person.get("full_name") or ""
            title = person.get("current_position") or person.get("headline") or ""

            # Track first LinkedIn-reachable person for the note fallback
            if not chosen_linkedin_person and li_url:
                chosen_linkedin_person = person

            if channel in ("email", "both") and emails_sent < max_emails:
                # Already-emailed dedup
                if email and company_url and _check_already_emailed(email, company_url):
                    print(f"  ⏭️  Already emailed {name} ({title})")
                    continue

                if email:
                    chosen_email_person = person
                    chosen_email = email
                    print(f"  ✅ DB email for {name} ({title})")
                    break

                if co_session and li_url:
                    print(f"  🔑 Revealing email for {name} ({title})...")
                    rv = _reveal_email(co_session, li_url, name)
                    if rv["status"] == "auth_failed":
                        print("  ❌ ContactOut auth failed — refresh cookies.json")
                        co_session = None
                        continue
                    if rv["status"] == "credit_exhausted":
                        print("  ❌ ContactOut credits exhausted")
                        co_session = None
                        continue
                    revealed = rv.get("work_email") or rv.get("personal_email")
                    if revealed:
                        chosen_email_person = person
                        chosen_email = revealed
                        print(f"  ✅ Revealed: {revealed}")
                        break
                    print(f"  ℹ️  No email for {name}, trying next...")

        # ─── Email path ────────────────────────────────────────────
        if chosen_email_person and chosen_email and emails_sent < max_emails:
            persona = _classify_persona(chosen_email_person)
            subject_variant = _pick_subject_variant(emails_sent)
            print(f"  🎯 Persona: {persona} | Subject variant: {subject_variant}")
            print("  ✍️  Generating cold email...")
            pitch = _generate_cold_email(
                model, cand, job, research, chosen_email_person,
                persona, subject_variant,
            )
            print(f"  📝 Subject: {pitch['subject']}")
            print(f"  💡 Pitch: {pitch.get('pitch_summary', '')}")

            if dry_run:
                print("  🏷️  DRY RUN — email not sent")
                status, outreach_status, send_error, msg_id = "dry_run", "dry_run", None, None
            else:
                print(f"  📤 Sending to {chosen_email}...")
                send_result = _send_email(
                    to_email=chosen_email,
                    to_name=chosen_email_person.get("full_name", ""),
                    subject=pitch["subject"],
                    body=pitch["body"],
                )
                status = send_result["status"]
                send_error = send_result.get("error")
                msg_id = send_result.get("message_id")
                outreach_status = "sent" if status == "sent" else "failed"
                if status == "sent":
                    print(f"  ✅ Email sent! (Message-Id: {msg_id})")
                    emails_sent += 1
                else:
                    print(f"  ❌ Send failed: {send_error}")

            _log_outreach_email(
                job_id=job_id, company_name=company_name,
                company_linkedin_url=company_url,
                recipient=chosen_email_person, persona=persona,
                email_addr=chosen_email,
                subject=pitch["subject"], body=pitch["body"],
                pitch_summary=pitch.get("pitch_summary", ""),
                personalization=pitch.get("personalization", ""),
                message_id=msg_id,
                status=status, outreach_status=outreach_status,
                error=send_error,
            )

            results.append({
                "job_id": job_id, "company": company_name, "channel": "email",
                "recipient": chosen_email_person.get("full_name"),
                "recipient_title": chosen_email_person.get("current_position"),
                "persona": persona, "email": chosen_email,
                "subject": pitch["subject"],
                "pitch_summary": pitch.get("pitch_summary"),
                "status": status, "outreach_status": outreach_status,
            })

        # ─── LinkedIn note fallback ────────────────────────────────
        elif channel in ("linkedin", "both") and chosen_linkedin_person and notes_logged < max_linkedin_notes:
            li_url = chosen_linkedin_person.get("linkedin_url") or ""
            if _check_linkedin_note_exists(li_url):
                print(f"  ⏭️  LinkedIn note already exists for {chosen_linkedin_person.get('full_name')}")
                results.append({
                    "job_id": job_id, "company": company_name,
                    "status": "skipped", "reason": "linkedin_note_exists",
                })
                continue

            persona = _classify_persona(chosen_linkedin_person)
            print(f"  🎯 Persona: {persona} | Channel: LinkedIn note (no email)")
            print("  ✍️  Generating 300-char note...")
            note = _generate_linkedin_note(
                model, cand, job, research, chosen_linkedin_person, persona,
            )
            char_count = len(note.get("note_text", ""))
            print(f"  📝 Note ({char_count} chars): {note['note_text']}")

            _log_linkedin_note(
                job_id=job_id, company_name=company_name,
                company_linkedin_url=company_url,
                recipient=chosen_linkedin_person, persona=persona,
                note_text=note["note_text"],
                personalization=note.get("personalization", ""),
                pitch_summary=note.get("pitch_summary", ""),
                status="dry_run" if dry_run else "pending",
            )
            notes_logged += 1
            print(f"  ✅ Note stored in DB ({'dry_run' if dry_run else 'pending manual send'})")

            results.append({
                "job_id": job_id, "company": company_name, "channel": "linkedin",
                "recipient": chosen_linkedin_person.get("full_name"),
                "recipient_title": chosen_linkedin_person.get("current_position"),
                "persona": persona,
                "linkedin_url": li_url,
                "note_text": note["note_text"],
                "char_count": char_count,
                "status": "dry_run" if dry_run else "note_logged",
            })

        else:
            print("  ⏭️  No reachable decision-maker — skipping")
            results.append({
                "job_id": job_id, "company": company_name,
                "status": "skipped", "reason": "no_channel_reachable",
            })

        # Rate limit
        time.sleep(random.uniform(1.0, 2.0))

    # Save snapshot
    timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    outfile = DATA_DIR / f"outreach_{timestamp}.json"
    with open(outfile, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print(f"\n💾 Outreach results saved to: {outfile}")

    return results


# ─────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────

def _main():
    import argparse
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Founder outreach pipeline")
    parser.add_argument("--dry-run", action="store_true",
                        help="Generate pitches but don't send emails / mark notes as pending")
    parser.add_argument("--max-emails", type=int, default=5,
                        help="Max cold emails to send (default: 5)")
    parser.add_argument("--max-linkedin-notes", type=int, default=20,
                        help="Max LinkedIn notes to generate (default: 20)")
    parser.add_argument("--channel", choices=["email", "linkedin", "both"], default="both",
                        help="Which channels to attempt (default: both)")
    parser.add_argument("--min-tier", default="A",
                        help="Minimum job tier to target (default: A)")
    args = parser.parse_args()

    print("🔧 Running migrations...")
    db.run_migrations()

    print(f"📊 Loading {args.min_tier}+ tier jobs from DB...")
    jobs = db.get_scored_jobs(min_tier=args.min_tier)
    if not jobs:
        print("  ℹ️  No qualifying jobs found.")
        return

    print(f"  ✅ {len(jobs)} qualifying jobs loaded")

    results = run_outreach(
        jobs,
        dry_run=args.dry_run,
        max_emails=args.max_emails,
        max_linkedin_notes=args.max_linkedin_notes,
        channel=args.channel,
    )

    sent      = sum(1 for r in results if r.get("status") == "sent")
    dry       = sum(1 for r in results if r.get("status") == "dry_run")
    notes     = sum(1 for r in results if r.get("status") == "note_logged")
    skipped   = sum(1 for r in results if r.get("status") == "skipped")
    failed    = sum(1 for r in results if r.get("status") == "failed")
    print(f"\n{'═'*48}")
    print("📧 Outreach Summary")
    print(f"{'═'*48}")
    print(f"  Emails sent: {sent} | Dry-run: {dry} | LinkedIn notes: {notes} | Skipped: {skipped} | Failed: {failed}")


if __name__ == "__main__":
    _main()
