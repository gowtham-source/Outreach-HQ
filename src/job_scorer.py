"""Job Priority Scoring Module.

Scores each scraped job across 5 weighted dimensions and assigns a priority tier.
Only S/A/B/C-tier jobs proceed to Phase 2 (people search) and Phase 3 (company enrichment).
"Skip" tier jobs are stored in DB with tier="Skip" and never processed further.

Dimensions:
    1. Role Relevance      — 30 pts  (hard filter on title + JD keywords)
    2. Country/Visa        — 25 pts  (location priority for visa strategy)
    3. Salary              — 25 pts  (normalized to annual USD, interpolated)
    4. Company Quality     — 12 pts  (AI-native, funding, stack signals)
    5. Experience Gap      —  8 pts  (penalise but never auto-skip)

Total: 100 pts

Priority Tiers:
    S  (80-100) — apply same day + HR outreach
    A  (65-79)  — apply within 48h + outreach
    B  (50-64)  — apply this week, standard message
    C  (35-49)  — apply if queue is light
    Skip (0-34) — do not process further
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


# ─────────────────────────────────────────────────────────────────────────────
# Dimension 1 — Role Relevance
# ─────────────────────────────────────────────────────────────────────────────

_ROLE_KEYWORDS: dict[str, list[str]] = {
    "exact_match": [
        "ai engineer", "applied ai engineer", "ml engineer",
        "llm engineer", "genai engineer", "machine learning engineer",
        "applied machine learning", "ai research engineer",
        "llm infrastructure", "ai platform engineer",
    ],
    "strong_match": [
        "deep learning engineer", "nlp engineer", "foundation model",
        "ai backend engineer", "inference engineer", "model engineer",
        "generative ai", "large language model",
    ],
    "weak_match": [
        "data scientist", "ai developer", "ml ops", "mlops engineer",
        "ai product engineer", "research engineer",
    ],
    "disqualify": [
        "data analyst", "business analyst", "bi engineer",
        "data entry", "prompt engineer only", "ai trainer",
    ],
}

# Bonus keywords found anywhere in title + first 200 words of JD
_BONUS_JD_KEYWORDS: list[str] = [
    "agentic", "rag", "retrieval-augmented", "multimodal", "multi-modal",
    "llm orchestration", "transformer architecture", "distributed training",
]

_ROLE_SCORES = {
    "exact_match":  30,
    "strong_match": 22,
    "weak_match":   12,
    "disqualify":   -100,
    "no_match":     0,
}


def _role_tier(text: str) -> str:
    """Return the match tier for a given text (lowercased)."""
    for tier in ("disqualify", "exact_match", "strong_match", "weak_match"):
        for kw in _ROLE_KEYWORDS[tier]:
            if kw in text:
                return tier
    return "no_match"


def score_role(job: dict) -> int:
    """Dimension 1: Role Relevance (0–30, or -100 for disqualified)."""
    title = (job.get("title") or "").lower()
    description = (job.get("description") or "")
    jd_preview = description[:1000].lower()    # first ~200 words

    tier = _role_tier(title)
    if tier == "no_match":
        # Try JD title mentions
        tier = _role_tier(jd_preview)

    base = _ROLE_SCORES[tier]
    if base <= 0:
        return base

    # JD bonus — up to 8 points for advanced stack/paradigm mentions
    bonus_hits = sum(1 for kw in _BONUS_JD_KEYWORDS if kw in jd_preview)
    bonus = min(8, bonus_hits * 2)
    return min(30, base + bonus)


# ─────────────────────────────────────────────────────────────────────────────
# Dimension 2 — Country & Visa Priority
# ─────────────────────────────────────────────────────────────────────────────

_COUNTRY_SCORES: dict[str, int] = {
    # S-tier — fast hiring, visa-friendly, strong AI market
    "uae": 25, "dubai": 25, "abu dhabi": 25,
    # A-tier — EU Blue Card, active international hiring
    "germany": 22, "berlin": 22, "munich": 22, "frankfurt": 22,
    # A-minus
    "singapore": 21,
    "uk": 20, "united kingdom": 20, "london": 20,
    # B-tier
    "austria": 18, "vienna": 18,
    "netherlands": 17, "amsterdam": 17,
    "ireland": 17, "dublin": 17,
    "sweden": 16, "stockholm": 16,
    "switzerland": 16, "zurich": 16,
    "denmark": 15, "copenhagen": 15,
    "malaysia": 14, "kuala lumpur": 14,
    # C-tier
    "japan": 8, "tokyo": 8,
    # D-tier
    "us": 4, "usa": 4, "united states": 4,
    # Remote
    "remote": 12,
}

# Known US-based company domain suffixes for remote-but-US-company detection
_US_COMPANY_SIGNALS: list[str] = [".com", "inc.", "llc", "corp"]


def score_country(job: dict) -> int:
    """Dimension 2: Country & Visa Priority (0–25)."""
    location_raw = (job.get("location") or "").lower()
    company_hq = (job.get("company_linkedin_url") or "").lower()

    is_remote = "remote" in location_raw

    # Scan for country/city matches in location string
    best = 0
    for key, pts in _COUNTRY_SCORES.items():
        if key == "remote":
            continue
        if key in location_raw:
            best = max(best, pts)

    if best > 0:
        return best

    if is_remote:
        # Remote + US company signals → score as US
        if any(sig in company_hq for sig in [".us", "united states"]):
            return _COUNTRY_SCORES["us"]
        # Remote + EU signals in company URL → try to extract
        for key, pts in _COUNTRY_SCORES.items():
            if key in company_hq and key not in ("remote", "us", "usa", "united states"):
                return pts
        return _COUNTRY_SCORES["remote"]

    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Dimension 3 — Salary / Compensation
# ─────────────────────────────────────────────────────────────────────────────

# Annual USD thresholds per country
_SALARY_THRESHOLDS: dict[str, dict] = {
    "uae":          {"min": 80_000,  "target": 120_000},
    "dubai":        {"min": 80_000,  "target": 120_000},
    "abu dhabi":    {"min": 80_000,  "target": 120_000},
    "germany":      {"min": 65_000,  "target": 100_000},
    "uk":           {"min": 70_000,  "target": 110_000},
    "united kingdom": {"min": 70_000, "target": 110_000},
    "singapore":    {"min": 70_000,  "target": 110_000},
    "austria":      {"min": 60_000,  "target": 90_000},
    "netherlands":  {"min": 65_000,  "target": 100_000},
    "ireland":      {"min": 65_000,  "target": 100_000},
    "sweden":       {"min": 60_000,  "target": 90_000},
    "switzerland":  {"min": 80_000,  "target": 130_000},
    "denmark":      {"min": 60_000,  "target": 90_000},
    "malaysia":     {"min": 30_000,  "target": 55_000},
    "japan":        {"min": 50_000,  "target": 80_000},
    "us":           {"min": 120_000, "target": 180_000},
    "usa":          {"min": 120_000, "target": 180_000},
    "united states": {"min": 120_000, "target": 180_000},
}

# Proxy score when salary is not listed (by company stage signal)
_COMPANY_STAGE_PROXY: dict[str, int] = {
    "series_b_plus": 18,
    "enterprise":    20,
    "startup_early": 12,
    "unknown":       14,
}

# Approximate FX rates to USD (refresh periodically)
_FX_TO_USD: dict[str, float] = {
    "usd": 1.0,
    "$":   1.0,
    "gbp": 1.27,
    "£":   1.27,
    "eur": 1.08,
    "€":   1.08,
    "aed": 0.272,
    "sgd": 0.74,
    "myr": 0.21,
    "jpy": 0.0066,
    "chf": 1.12,
    "sek": 0.094,
    "dkk": 0.145,
}

_SALARY_PATTERN = re.compile(
    r"([€$£]|AED|SGD|MYR|JPY|CHF|SEK|DKK|GBP|EUR|USD)?\s*"
    r"([\d,]+(?:\.\d+)?)\s*[kK]?"
    r"(?:\s*[-–]\s*"
    r"([€$£]|AED|SGD|MYR|JPY|CHF|SEK|DKK|GBP|EUR|USD)?\s*"
    r"([\d,]+(?:\.\d+)?)\s*[kK]?)?"
    r"(?:\s*/\s*(month|year|hour|day|annum|yr|mo|hr))?",
    re.IGNORECASE,
)


def _parse_salary_to_annual_usd(salary_text: str) -> float | None:
    """Parse salary string → annual USD float, or None if unparseable."""
    if not salary_text:
        return None

    text = salary_text.strip()
    m = _SALARY_PATTERN.search(text)
    if not m:
        return None

    currency_sym = (m.group(1) or m.group(3) or "usd").lower().lstrip()
    raw_lo = m.group(2)
    raw_hi = m.group(4)
    period = (m.group(5) or "year").lower()

    def _to_float(s: str) -> float:
        s = s.replace(",", "")
        val = float(s)
        # Handle "k" suffix in the original string
        if re.search(r"\d\s*[kK]", salary_text):
            val *= 1000
        return val

    try:
        lo = _to_float(raw_lo)
        hi = _to_float(raw_hi) if raw_hi else lo
        mid = (lo + hi) / 2
    except (ValueError, TypeError):
        return None

    fx = _FX_TO_USD.get(currency_sym, 1.0)

    period_mult = {
        "year": 1, "annum": 1, "yr": 1,
        "month": 12, "mo": 12,
        "day": 260,
        "hour": 2080, "hr": 2080,
    }.get(period, 1)

    return mid * fx * period_mult


def _detect_company_stage(job: dict) -> str:
    """Heuristic detection of company stage from JD text."""
    text = (
        (job.get("description") or "") + " " +
        (job.get("company_name") or "")
    ).lower()
    if any(kw in text for kw in ["series c", "series d", "series e", "public", "ipo", "nasdaq", "nyse"]):
        return "enterprise"
    if any(kw in text for kw in ["series b", "series b+", "funded"]):
        return "series_b_plus"
    if any(kw in text for kw in ["seed", "series a", "pre-seed", "early stage"]):
        return "startup_early"
    # Large enterprise signals
    if any(kw in text for kw in ["fortune 500", "global team", "10,000 employees", "50,000"]):
        return "enterprise"
    return "unknown"


def score_salary(job: dict) -> int:
    """Dimension 3: Salary / Compensation (0–25)."""
    salary_text = job.get("salary") or ""
    location_raw = (job.get("location") or "").lower()

    # Detect country for threshold lookup
    country_key = "unknown"
    for key in _SALARY_THRESHOLDS:
        if key in location_raw:
            country_key = key
            break

    annual_usd = _parse_salary_to_annual_usd(salary_text)

    if annual_usd is None:
        # No salary listed — use company stage proxy
        stage = _detect_company_stage(job)
        return _COMPANY_STAGE_PROXY.get(stage, 14)

    if country_key == "unknown":
        # Can't judge without country context — give neutral score
        return 12

    t = _SALARY_THRESHOLDS[country_key]
    if annual_usd < t["min"]:
        return 0
    if annual_usd >= t["target"]:
        return 25
    ratio = (annual_usd - t["min"]) / (t["target"] - t["min"])
    return round(ratio * 25)


# ─────────────────────────────────────────────────────────────────────────────
# Dimension 4 — Company Quality Signals
# ─────────────────────────────────────────────────────────────────────────────

_COMPANY_SIGNALS: dict[str, int] = {
    # Positive
    "ai_native":        4,
    "series_b_plus":    3,
    "tech_stack_match": 3,
    "research_culture": 2,
    "open_source":      2,
    # Negative
    "consulting_firm":  -3,
    "agency":           -3,
    "no_tech_detail":   -2,
    "very_large_corp":  -1,
}

_AI_NATIVE_TERMS  = ["ai-first", "ai native", "ai product", "llm", "generative ai", "foundation model", "ai lab"]
_TECH_STACK_TERMS = ["pytorch", "langchain", "huggingface", "hugging face", "fsdp", "vllm", "triton",
                     "transformers", "cuda", "ray", "deepspeed", "onnx", "mlflow"]
_RESEARCH_TERMS   = ["arxiv", "research paper", "open source", "github", "neurips", "icml", "iclr"]
_CONSULTING_TERMS = ["staffing", "body shop", "consulting services", "outsourcing", "placement", "contract to hire"]
_AGENCY_TERMS     = ["recruitment agency", "talent agency", "staffing agency"]
_CORP_TERMS       = ["fortune 500", "100,000 employees", "200,000 employees"]


def score_company(job: dict) -> int:
    """Dimension 4: Company Quality Signals (0–12, clamped)."""
    text = (
        (job.get("description") or "") + " " +
        (job.get("company_name") or "") + " "
    ).lower()

    total = 0

    if any(t in text for t in _AI_NATIVE_TERMS):
        total += _COMPANY_SIGNALS["ai_native"]
    if any(t in text for t in _TECH_STACK_TERMS):
        total += _COMPANY_SIGNALS["tech_stack_match"]
    if any(t in text for t in _RESEARCH_TERMS):
        total += _COMPANY_SIGNALS["research_culture"]
    if "open source" in text or "open-source" in text:
        total += _COMPANY_SIGNALS["open_source"]

    stage = _detect_company_stage(job)
    if stage in ("series_b_plus", "enterprise"):
        total += _COMPANY_SIGNALS["series_b_plus"]

    if any(t in text for t in _CONSULTING_TERMS):
        total += _COMPANY_SIGNALS["consulting_firm"]
    if any(t in text for t in _AGENCY_TERMS):
        total += _COMPANY_SIGNALS["agency"]
    if any(t in text for t in _CORP_TERMS):
        total += _COMPANY_SIGNALS["very_large_corp"]

    # No tech detail — vague JD
    tech_mentions = sum(1 for t in _TECH_STACK_TERMS if t in text)
    if tech_mentions == 0 and len(text) < 500:
        total += _COMPANY_SIGNALS["no_tech_detail"]

    return max(0, min(12, total))


# ─────────────────────────────────────────────────────────────────────────────
# Dimension 5 — Experience Requirement Gap
# ─────────────────────────────────────────────────────────────────────────────

YOUR_YEARS_EXPERIENCE = 1.5

_EXP_PATTERN = re.compile(
    r"(\d+)\+?\s*(?:to|-)\s*(\d+)?\s*years?|(\d+)\+\s*years?|(\d+)\s*years?\s+(?:of\s+)?(?:experience|exp)",
    re.IGNORECASE,
)


def _extract_required_years(job: dict) -> int | None:
    """Extract the minimum years of experience from job description."""
    text = (job.get("description") or "") + " " + (job.get("title") or "")
    m = _EXP_PATTERN.search(text)
    if not m:
        return None
    # Take the lower bound of any range found
    groups = [int(g) for g in m.groups() if g is not None]
    return min(groups) if groups else None


def score_experience(job: dict) -> int:
    """Dimension 5: Experience Requirement Gap (0–8, never auto-disqualifies)."""
    required = _extract_required_years(job)
    if required is None:
        return 6    # no requirement stated — mild positive

    gap = required - YOUR_YEARS_EXPERIENCE

    if gap <= 0:
        return 8
    elif gap <= 1:
        return 7
    elif gap <= 2:
        return 5
    elif gap <= 3:
        return 3
    elif gap <= 5:
        return 1
    else:
        return 0


# ─────────────────────────────────────────────────────────────────────────────
# Override Rules
# ─────────────────────────────────────────────────────────────────────────────

_FORCE_S_SIGNALS: list[tuple[str, ...]] = [
    ("agentic", "rag", "multimodal"),           # perfect stack match (all 3)
    ("visa sponsorship",),
    ("relocation",),
]

_FORCE_SKIP_SIGNALS: list[str] = [
    "security clearance",
    "polygraph",
    "10+ years",
    "10 years of experience",
    "12 years",
    "15 years",
    "us citizen only",
    "must be authorized to work",
]

_FORCE_SKIP_DISQUALIFY_ROLES: list[str] = [
    "data analyst", "business analyst", "bi engineer", "data entry",
    "prompt engineer only", "ai trainer",
]


def _check_force_skip(job: dict) -> bool:
    text = (
        (job.get("description") or "") + " " +
        (job.get("title") or "")
    ).lower()
    for signal in _FORCE_SKIP_SIGNALS:
        if signal in text:
            return True
    for role in _FORCE_SKIP_DISQUALIFY_ROLES:
        if role in (job.get("title") or "").lower():
            return True
    return False


def _check_force_s(job: dict, annual_usd: float | None) -> bool:
    if annual_usd and annual_usd >= 150_000:
        return True
    text = (
        (job.get("description") or "") + " " +
        (job.get("title") or "")
    ).lower()
    for required_group in _FORCE_S_SIGNALS:
        if all(sig in text for sig in required_group):
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Composite Scorer
# ─────────────────────────────────────────────────────────────────────────────

PRIORITY_TIERS: dict[str, range] = {
    "S":    range(80, 101),
    "A":    range(65, 80),
    "B":    range(50, 65),
    "C":    range(35, 50),
    "Skip": range(0, 35),
}


@dataclass
class ScoredJob:
    job: dict
    score_role:       int = 0
    score_country:    int = 0
    score_salary:     int = 0
    score_company:    int = 0
    score_experience: int = 0
    composite:        int = 0
    tier:             str = "Skip"
    force_override:   str = ""    # "S" | "Skip" | ""
    breakdown:        dict = field(default_factory=dict)

    def to_db_dict(self) -> dict:
        return {
            "score_role":       self.score_role,
            "score_country":    self.score_country,
            "score_salary":     self.score_salary,
            "score_company":    self.score_company,
            "score_experience": self.score_experience,
            "composite_score":  self.composite,
            "priority_tier":    self.tier,
            "force_override":   self.force_override or None,
        }


def _normalize_for_scoring(job: dict) -> dict:
    """Flatten raw harvestapi LinkedIn job dict into the flat schema scorers expect.

    If the job already uses flat field names (e.g. DB rows), this is a no-op.
    """
    source = job.get("_source", "linkedin")
    if source != "linkedin":
        return job

    # Only normalise when nested dicts are present (i.e. raw harvestapi data)
    if not isinstance(job.get("location"), dict) and not isinstance(job.get("company"), dict):
        return job

    company_obj = job.get("company") or {}
    loc_obj     = job.get("location") or {}
    salary_obj  = job.get("salary") or {}
    apply_method = job.get("applyMethod") or {}

    flat = dict(job)  # keep all original keys
    flat["company_name"] = (
        company_obj.get("name") if isinstance(company_obj, dict) else None
    ) or job.get("companyName") or job.get("company_name")
    flat["company_linkedin_url"] = (
        company_obj.get("linkedinUrl") if isinstance(company_obj, dict) else None
    ) or job.get("companyLinkedinUrl") or job.get("company_linkedin_url")
    flat["location"] = (
        loc_obj.get("linkedinText") if isinstance(loc_obj, dict) else loc_obj
    ) or job.get("_search_location") or ""
    flat["salary"] = (
        salary_obj.get("text") if isinstance(salary_obj, dict) else str(salary_obj)
    ) if salary_obj else None
    flat["description"] = job.get("descriptionText") or job.get("description") or ""
    flat["apply_url"] = (
        apply_method.get("companyApplyUrl") if isinstance(apply_method, dict) else None
    ) or job.get("easyApplyUrl") or job.get("apply_url") or job.get("linkedinUrl")
    flat["job_url"] = job.get("linkedinUrl") or job.get("job_url")
    return flat


def score_job(job: dict) -> ScoredJob:
    """Score a single job dict and return a ScoredJob with all dimension details."""
    job = _normalize_for_scoring(job)
    result = ScoredJob(job=job)

    # Hard skip check first (before anything else)
    if _check_force_skip(job):
        result.tier = "Skip"
        result.force_override = "Skip"
        result.breakdown = {"reason": "force_skip"}
        return result

    # Compute dimensions
    r = score_role(job)
    if r <= -100:
        result.tier = "Skip"
        result.force_override = "Skip"
        result.score_role = -100
        result.breakdown = {"reason": "disqualified_role"}
        return result

    c  = score_country(job)
    sal_text = job.get("salary") or ""
    annual_usd = _parse_salary_to_annual_usd(sal_text)
    s  = score_salary(job)
    co = score_company(job)
    e  = score_experience(job)

    composite = r + c + s + co + e
    composite = max(0, min(100, composite))

    # Force S override
    if _check_force_s(job, annual_usd):
        tier = "S"
        result.force_override = "S"
    else:
        tier = "Skip"
        for t, rng in PRIORITY_TIERS.items():
            if composite in rng:
                tier = t
                break

    result.score_role       = r
    result.score_country    = c
    result.score_salary     = s
    result.score_company    = co
    result.score_experience = e
    result.composite        = composite
    result.tier             = tier
    result.breakdown = {
        "role":       r,
        "country":    c,
        "salary":     s,
        "company":    co,
        "experience": e,
        "total":      composite,
        "tier":       tier,
    }
    return result


def score_jobs(jobs: list[dict]) -> list[ScoredJob]:
    """Score a list of job dicts. Returns all scored jobs sorted by composite desc."""
    scored = [score_job(j) for j in jobs]
    scored.sort(key=lambda x: x.composite, reverse=True)
    return scored


def filter_for_next_stage(
    scored_jobs: list[ScoredJob],
    min_tier: str = "B",
) -> list[ScoredJob]:
    """Return only jobs that meet or exceed min_tier threshold.

    Used to gate Phase 2 (people search) and Phase 3 (company enrichment)
    so we only enrich companies/contacts for jobs worth pursuing.

    min_tier: "S" | "A" | "B" | "C"  (default "B")
    """
    tier_order = ["S", "A", "B", "C", "Skip"]
    cutoff_idx = tier_order.index(min_tier)
    qualifying_tiers = set(tier_order[:cutoff_idx + 1])
    return [sj for sj in scored_jobs if sj.tier in qualifying_tiers]


def print_score_summary(scored_jobs: list[ScoredJob]) -> None:
    """Print a concise scoring summary to stdout."""
    tier_counts: dict[str, int] = {"S": 0, "A": 0, "B": 0, "C": 0, "Skip": 0}
    for sj in scored_jobs:
        tier_counts[sj.tier] = tier_counts.get(sj.tier, 0) + 1

    total = len(scored_jobs)
    actionable = total - tier_counts["Skip"]
    print(f"\n📊 Scoring Results — {total} jobs processed")
    print(f"   ⭐ S-tier : {tier_counts['S']:>4}  (apply same day)")
    print(f"   🟢 A-tier : {tier_counts['A']:>4}  (apply within 48h)")
    print(f"   🟡 B-tier : {tier_counts['B']:>4}  (apply this week)")
    print(f"   🟠 C-tier : {tier_counts['C']:>4}  (low priority)")
    print(f"   ❌ Skip   : {tier_counts['Skip']:>4}  (filtered out)")
    print(f"   ✅ Actionable total: {actionable}")
    print()

    top = [sj for sj in scored_jobs if sj.tier in ("S", "A")][:10]
    if top:
        print("🏆 Top jobs:")
        for sj in top:
            title     = (sj.job.get("title") or "N/A")[:45]
            company   = (sj.job.get("company_name") or "N/A")[:30]
            location  = (sj.job.get("location") or "N/A")[:25]
            print(f"   [{sj.tier}] {sj.composite:>3}pt  {title:<45}  {company:<30}  {location}")
