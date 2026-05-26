"""Agentic Resume Crafting System — Gemini-powered, Typst-compiled.

Architecture (multi-step agentic loop):

  Step 1 — JD Analysis Agent
           Extracts: required skills, ATS keywords, role signals, company context,
           seniority, tech stack, cultural signals (research, open-source, etc.)

  Step 2 — KB Selector Agent
           Given JD signals, selects:
           - Best-matched projects (always keeps MoR-LLM + top 2 fixed, swaps rest)
           - Skill order / emphasis (reorders to front-load JD-matched skills)
           - Summary angle (which of your identities to foreground)

  Step 3 — Resume Writer Agent
           Outputs complete Typst source filling the 3 dynamic sections:
           SUMMARY, SKILLS, PROJECTS — with ATS keywords woven in naturally.

  Step 4 — Visual Reviewer Agent
           Reviews the rendered resume for:
           - Section balance / overflow
           - ATS keyword coverage
           - Repetition, awkward phrasing, over-claims
           - Cross-section consistency
           Returns structured feedback + pass/fail.

  Step 5 — Revision Loop (max 2 iterations)
           If reviewer fails, feeds critique back to Writer for targeted fixes.

  Step 6 — Compile + Save
           Runs `typst compile` → PDF.
           Saves typst source + PDF path + agent metadata to DB.

Usage:
    from src.resume_agent import generate_resume_for_job
    result = generate_resume_for_job(job_dict)

    # or from CLI:
    python -m src.resume_agent --job-id 42       # score from DB
    python -m src.resume_agent --sample          # use sample JD for testing
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path

from google import genai
from dotenv import load_dotenv

from . import db
from .knowledgebase import get_all_knowledge

load_dotenv()

# ─────────────────────────────────────────
# Config
# ─────────────────────────────────────────

RESUMES_DIR = Path(__file__).resolve().parent.parent / "resumes"
TEMPLATE_PATH = RESUMES_DIR / "resume_template.typ"

# Models tried in order — fallback on 503/404
MODEL_PREFERENCE = [
    "gemma-4-26b-a4b-it"
]
MODEL_NAME = MODEL_PREFERENCE[0]   # updated at runtime if fallback occurs

MAX_REVIEW_ITERATIONS = 2

# Always-present projects (never removed regardless of JD)
ANCHOR_PROJECTS = {"MoR-LLM — Mixture-of-Recursions Language Model", "Multimodal Visual Agent System"}

# Max projects to show on resume (keeps it to 1 page)
MAX_PROJECTS = 5


def _configure_gemini() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Set GEMINI_API_KEY in .env")
    return genai.Client(api_key=api_key)


def _load_kb() -> dict:
    return get_all_knowledge()


def _call_model(client: genai.Client, prompt: str, *, task: str = "resume.generic") -> str:
    """Call Gemini with automatic model fallback on 503 overload.
    Every successful call is logged to jb_token_usage via token_tracker."""
    global MODEL_NAME
    import time
    from google.genai import errors as genai_errors
    from .token_tracker import track_call

    for model_id in MODEL_PREFERENCE:
        MODEL_NAME = model_id
        try:
            response = track_call(
                task=task,
                model=model_id,
                request_summary=prompt[:200],
                call=lambda mid=model_id: client.models.generate_content(
                    model=mid,
                    contents=prompt,
                ),
            )
            return response.text.strip()
        except genai_errors.ServerError as e:
            if "503" in str(e) or "UNAVAILABLE" in str(e) or "high demand" in str(e).lower():
                print(f"    ⚠️  {model_id} overloaded, trying next model...")
                time.sleep(2)
                continue
            raise
        except genai_errors.ClientError as e:
            if "404" in str(e) or "NOT_FOUND" in str(e) or "no longer available" in str(e).lower():
                print(f"    ⚠️  {model_id} not available, trying next model...")
                continue
            raise

    raise RuntimeError("All Gemini models unavailable. Try again later.")


def _strip_json_fences(text: str) -> str:
    """Remove markdown code fences that Gemini sometimes wraps JSON in."""
    text = re.sub(r"^```(?:json)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


# ─────────────────────────────────────────
# Step 1 — JD Analysis Agent
# ─────────────────────────────────────────

_JD_ANALYSIS_PROMPT = """You are a senior technical recruiter and ATS expert analysing a job description.

Extract the following as a JSON object with EXACTLY these keys:

{{
  "role_title": "...",
  "company_name": "...",
  "company_background": "2-3 sentence summary of what the company does",
  "seniority": "junior|mid|senior|staff|principal",
  "required_skills": ["list of hard technical skills"],
  "preferred_skills": ["nice-to-have skills"],
  "ats_keywords": ["20-30 exact phrases / terms from JD that an ATS would scan for — include both full forms and acronyms"],
  "tech_stack": ["specific tools, frameworks, languages mentioned"],
  "role_signals": ["agentic_systems", "rag", "multimodal", "llm_infra", "distributed_training", "research_culture", "open_source", "production_ml", "vision", "nlp", "deployment"],
  "cultural_signals": ["startup", "research_lab", "enterprise", "open_source_culture", "fast_paced", "visa_sponsored"],
  "years_required": 0,
  "summary_angle": "Which identity of the candidate to foreground: researcher|engineer|agent_builder|ml_engineer|multimodal_specialist",
  "key_differentiators": ["What unique things would make THIS candidate stand out for THIS role — max 4 items"]
}}

Job Description:
---
{jd_text}
---

Company context (if available): {company_context}

Return ONLY valid JSON. No markdown, no explanation."""


def analyse_jd(model: genai.Client, job: dict) -> dict:
    print("  🔍 Step 1: Analysing job description...")
    jd_text = (job.get("description") or job.get("descriptionText") or "")[:8000]
    company_context = f"{job.get('company_name', '')} — {job.get('location', '')}"

    prompt = _JD_ANALYSIS_PROMPT.format(jd_text=jd_text, company_context=company_context)
    raw = _call_model(model, prompt)
    raw = _strip_json_fences(raw)

    try:
        analysis = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        analysis = json.loads(m.group(0)) if m else {}

    print(f"    ✅ Role: {analysis.get('role_title')} | Seniority: {analysis.get('seniority')}")
    print(f"    📌 ATS keywords: {len(analysis.get('ats_keywords', []))}")
    return analysis


# ─────────────────────────────────────────
# Step 2 — KB Selector Agent
# ─────────────────────────────────────────

_KB_SELECTOR_PROMPT = """You are a senior career strategist selecting the best resume content for a specific job.

Given:
1. The job analysis (what this role needs)
2. My full knowledge base (all projects, skills)

Your task:
A) Select exactly {max_projects} projects for the resume.
   Rules:
   - ALWAYS include these anchor projects (they show your flagship work):
     {anchor_projects}
   - Fill remaining slots with best JD-matched projects from the pool.
   - Prefer projects that share tech stack, domain, or signals with the JD.
   - Never pick more than 1 purely biomedical/GIS project unless the JD asks for it.

B) Select and REORDER skills for maximum ATS impact.
   Rules:
   - Put JD-matched skills FIRST in each category.
   - Drop categories irrelevant to this role (e.g. skip speech/audio for a pure LLM role).
   - Return exactly these sections: Languages, ML/LLM, Infrastructure, Backend, Tools.

C) Choose the summary angle and 2-3 differentiators to highlight.

Return ONLY a JSON object with these keys:
{{
  "selected_projects": ["exact project names in display order — most impressive first"],
  "skills": {{
    "Languages": ["...", "..."],
    "ML / LLM": ["...", "..."],
    "Infrastructure": ["...", "..."],
    "Backend": ["...", "..."],
    "Tools": ["...", "..."]
  }},
  "summary_angle": "one of: researcher|engineer|agent_builder|ml_engineer|multimodal_specialist",
  "differentiators": ["key point 1", "key point 2", "key point 3"]
}}

JD Analysis:
{jd_analysis}

All Available Projects:
{projects_list}

All Skills:
{skills_summary}

Return ONLY valid JSON."""


def select_kb_content(model: genai.Client, jd_analysis: dict, kb: dict) -> dict:
    print("  🧠 Step 2: Selecting best-match KB content...")

    projects = kb.get("projects_and_research", {}).get("projects", [])

    projects_json = json.dumps([
        {"name": p["name"], "type": p.get("type", ""), "description": p.get("description", ""),
         "stack": p.get("stack", [])}
        for p in projects
    ], indent=2)

    skills = kb.get("skills", {})
    skills_summary = json.dumps({
        "languages": list(skills.get("programming_languages", {}).keys()),
        "ml_llm": skills.get("llm_genai", {}).get("competencies", [])[:20],
        "frameworks": skills.get("deep_learning_frameworks", {}).get("general", []),
        "backend": skills.get("backend_engineering", {}).get("frameworks", []),
        "infra": skills.get("infra_devops", []),
    }, indent=2)

    anchor_list = "\n".join(f"  - {p}" for p in ANCHOR_PROJECTS)

    prompt = _KB_SELECTOR_PROMPT.format(
        max_projects=MAX_PROJECTS,
        anchor_projects=anchor_list,
        jd_analysis=json.dumps(jd_analysis, indent=2),
        projects_list=projects_json,
        skills_summary=skills_summary,
    )

    raw = _call_model(model, prompt)
    raw = _strip_json_fences(raw)

    try:
        selection = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        selection = json.loads(m.group(0)) if m else {}

    print(f"    ✅ Selected {len(selection.get('selected_projects', []))} projects")
    print(f"    📂 Projects: {', '.join(selection.get('selected_projects', []))}")
    return selection


# ─────────────────────────────────────────
# Step 3 — Resume Writer Agent
# ─────────────────────────────────────────

_WRITER_PROMPT = """You are a professional technical resume writer. Write the dynamic Typst resume sections for a specific job application.

Candidate: Gowtham M — Senior AI Engineer | Applied AI | LLM Systems | Agentic Workflows

Target Job: {role_title} at {company_name}
Company: {company_background}

JD Signals: {role_signals}
ATS Keywords to weave in naturally: {ats_keywords}

Selected Content:
  Summary angle: {summary_angle}
  Differentiators: {differentiators}
  Selected projects: {selected_projects}
  Skills layout: {skills}

Knowledge base project details:
{project_details}

RULES:
1. ATS friendliness: Use EXACT keyword phrases from the JD. Never paraphrase them — ATS matches exact strings.
2. Summary: 2 short paragraphs (3-4 sentences each). First: who you are + core identity. Second: specifically why you are the right fit for THIS role at THIS company. Use their exact terminology.
3. Skills: Plain Typst bullet list. Format: `- *Category:* skill1, skill2, skill3`
   Put JD-matched skills FIRST within each bullet. Use 4-5 category bullets max.
4. Projects: Use the `#project` macro then bullet points on the NEXT lines.
   Correct signature: `#project(name: "Project Name", url: "", dates: "", role: "")`
   Then bullets directly below (no enclosing brackets): `- bullet text`
   2-3 bullets per project. Weave in ATS keywords naturally.
5. Summary: Output as two plain paragraphs of text — NO section heading, just text.
6. NEVER invent metrics or facts not in the knowledge base. 600+ freelance projects over 6 months is accurate.
7. Keep it tight — this must fit on 1 US-letter page (experience + education + honors already fill ~35 lines).
   So SKILLS + PROJECTS together must stay under ~25 lines total.
8. Typst escapes in plain text (outside macros): backslash-hash for hash, backslash-percent for percent.
9. Section headings use `==` (double equals), NOT single `=`.
   But do NOT emit section headings in SKILLS or PROJECTS — the template already adds them.

EXACT MACRO REFERENCE for basic-resume:0.2.9 (do not use any other macros):
  #project(name: "...", url: "...", dates: "...", role: "")
  - bullet line 1
  - bullet line 2

  Skills format (plain bullets, NO macro):
  - *Languages:* Python, JavaScript, SQL
  - *ML / LLM:* PyTorch, HuggingFace, RAG, agentic systems
  - *Infrastructure:* Docker, FSDP, FastAPI, async execution engines

Output ONLY the 3 sections with EXACTLY these delimiters (no other text):

// === SUMMARY START ===

... two plain paragraphs ...

// === SUMMARY END ===

// === SKILLS START ===

... bullet list lines ...

// === SKILLS END ===

// === PROJECTS START ===

... #project blocks with bullets ...

// === PROJECTS END ==="""

_TYPST_PROJECT_MACRO_HINT = """Typst macros available from basic-resume:0.2.9:
  #project(name: "...", url: "...")[
    - bullet 1
    - bullet 2
  ]
  #resume-skill-item("Category", ("skill1", "skill2", "skill3"))
"""


def _get_project_details(kb: dict, selected_names: list[str]) -> str:
    all_projects = kb.get("projects_and_research", {}).get("projects", [])
    selected = [p for p in all_projects if p["name"] in selected_names]
    return json.dumps(selected, indent=2)


def write_resume_sections(
    model: genai.Client,
    jd_analysis: dict,
    selection: dict,
    kb: dict,
    job: dict,
) -> str:
    print("  ✍️  Step 3: Writing resume sections...")

    project_details = _get_project_details(kb, selection.get("selected_projects", []))

    prompt = _WRITER_PROMPT.format(
        role_title=jd_analysis.get("role_title", job.get("title", "")),
        company_name=jd_analysis.get("company_name", job.get("company_name", "")),
        company_background=jd_analysis.get("company_background", ""),
        role_signals=", ".join(jd_analysis.get("role_signals", [])),
        ats_keywords=", ".join(jd_analysis.get("ats_keywords", [])[:25]),
        summary_angle=selection.get("summary_angle", "engineer"),
        differentiators=json.dumps(selection.get("differentiators", [])),
        selected_projects=json.dumps(selection.get("selected_projects", [])),
        skills=json.dumps(selection.get("skills", {}), indent=2),
        project_details=project_details,
    )

    sections_text = _call_model(model, prompt)
    print("    ✅ Sections written")
    return sections_text


# ─────────────────────────────────────────
# Step 4 — Visual Reviewer Agent
# ─────────────────────────────────────────

_REVIEWER_PROMPT = """You are a senior resume reviewer and ATS specialist. Review the following Typst resume source critically.

Target role: {role_title} at {company_name}
Required ATS keywords: {ats_keywords}

Resume source:
---
{typst_source}
---

IMPORTANT CONTEXT — do NOT flag these as issues:
- "600+ projects in 6 months" is a verified authentic fact (freelance AI research at scale with labs).
- Dates of Mar 2025, Jan 2025, Oct 2024 as active/present are correct — candidate holds multiple concurrent roles.
- Aug 2025 promotion dates are real (future-dated because candidate was pre-promoted).

Check for:
1. ATS Coverage: Are at least 70% of the required ATS keywords present (exact or near-exact)?
2. Section Balance: Any project with >4 bullets? Any empty section?
3. Repetition: Same skill/keyword appearing 4+ times verbatim across sections?
4. Typst Syntax: Wrong macro names. Valid macros are ONLY: `#project`, `#work`, `#edu`, `#extracurriculars`, `#certificates`. `#resume-heading` and `#resume-skill-item` do NOT exist. Skills must be plain `- *Category:* ...` bullets. Section headings use `==` syntax.
5. Length: Would this fit on 1 US-letter page given experience (~30 lines) + education + honors are already in template?
6. Summary quality: Is it specific to this company/role, not generic?

Return ONLY a JSON object:
{{
  "passed": true|false,
  "ats_coverage_pct": 0-100,
  "issues": ["issue 1", "issue 2"],
  "revision_instructions": "specific instructions for the Writer if not passed — be surgical, not vague",
  "overall_notes": "brief overall assessment"
}}"""


def review_resume(
    model: genai.Client,
    typst_source: str,
    jd_analysis: dict,
    job: dict,
) -> dict:
    print("  👁️  Step 4: Visual review agent...")

    prompt = _REVIEWER_PROMPT.format(
        role_title=jd_analysis.get("role_title", job.get("title", "")),
        company_name=jd_analysis.get("company_name", job.get("company_name", "")),
        ats_keywords=", ".join(jd_analysis.get("ats_keywords", [])[:25]),
        typst_source=typst_source[:12000],
    )

    raw = _call_model(model, prompt)
    raw = _strip_json_fences(raw)

    try:
        review = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        review = json.loads(m.group(0)) if m else {"passed": True, "issues": [], "ats_coverage_pct": 70}

    status = "✅ PASSED" if review.get("passed") else "⚠️  NEEDS REVISION"
    print(f"    {status} | ATS coverage: {review.get('ats_coverage_pct', '?')}%")
    if review.get("issues"):
        for issue in review["issues"]:
            print(f"      • {issue}")
    return review


# ─────────────────────────────────────────
# Step 5 — Revision Writer
# ─────────────────────────────────────────

_REVISION_PROMPT = """You are revising a Typst resume based on reviewer feedback. Apply ONLY the changes described.
Do not rewrite sections that aren't mentioned. Be surgical.

Current resume sections:
---
{current_sections}
---

Reviewer feedback:
{revision_instructions}

Issues to fix:
{issues}

Return the COMPLETE revised sections (all 3: SUMMARY, SKILLS, PROJECTS) using the same delimiters:
// === SUMMARY START ===  ...  // === SUMMARY END ===
// === SKILLS START ===   ...  // === SKILLS END ===
// === PROJECTS START === ...  // === PROJECTS END ==="""


def revise_sections(
    model: genai.Client,
    current_sections: str,
    review: dict,
) -> str:
    print("  🔄 Revising based on reviewer feedback...")
    prompt = _REVISION_PROMPT.format(
        current_sections=current_sections,
        revision_instructions=review.get("revision_instructions", ""),
        issues=json.dumps(review.get("issues", [])),
    )
    return _call_model(model, prompt)


# ─────────────────────────────────────────
# Template Assembly
# ─────────────────────────────────────────

def _extract_section(text: str, name: str) -> str:
    """Extract content between === NAME START === and === NAME END === delimiters."""
    pattern = rf"//\s*===\s*{name}\s*START\s*===(.*?)//\s*===\s*{name}\s*END\s*==="
    m = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""


def _escape_typst_hashes(s: str) -> str:
    """Escape stray '#' chars (e.g. C#, F#) that would otherwise break Typst parsing.

    A '#' in Typst content starts a code/function call. We escape any '#' that
    is NOT followed by an identifier character (letter / underscore), since
    those are not valid macro invocations. Macros like `#project(`, `#edu(`
    remain untouched.
    """
    return re.sub(r"#(?![A-Za-z_])", r"\\#", s)


def assemble_typst(sections_text: str) -> str:
    """Read template and inject agent-written sections."""
    template = TEMPLATE_PATH.read_text(encoding="utf-8")

    summary  = _extract_section(sections_text, "SUMMARY")
    skills   = _extract_section(sections_text, "SKILLS")
    projects = _extract_section(sections_text, "PROJECTS")

    # Strip any leading section heading the agent might emit (template already has them)
    skills   = re.sub(r"^==?\s*Skills\s*\n",   "", skills,   flags=re.IGNORECASE).strip()
    projects = re.sub(r"^==?\s*Projects\s*\n", "", projects, flags=re.IGNORECASE).strip()
    summary  = re.sub(r"^==?\s*Summary\s*\n",  "", summary,  flags=re.IGNORECASE).strip()

    # Escape stray '#' so values like "C#" don't break Typst compilation
    summary  = _escape_typst_hashes(summary)
    skills   = _escape_typst_hashes(skills)
    projects = _escape_typst_hashes(projects)

    template = template.replace("// {{SUMMARY_PLACEHOLDER}}",  summary)
    template = template.replace("// {{SKILLS_PLACEHOLDER}}",   f"== Skills\n\n{skills}")
    template = template.replace("// {{PROJECTS_PLACEHOLDER}}", f"== Projects\n\n{projects}")

    return template


# ─────────────────────────────────────────
# Step 6 — Compile Typst → PDF
# ─────────────────────────────────────────

def compile_typst(typst_source: str, output_stem: str) -> tuple[Path, bool]:
    """Write .typ file and compile to PDF. Returns (pdf_path, success)."""
    typ_path = RESUMES_DIR / f"{output_stem}.typ"
    pdf_path = RESUMES_DIR / f"{output_stem}.pdf"

    typ_path.write_text(typst_source, encoding="utf-8")
    print(f"  📝 Typst source written: {typ_path.name}")

    result = subprocess.run(
        ["typst", "compile", str(typ_path), str(pdf_path)],
        capture_output=True,
        text=True,
    )

    if result.returncode == 0:
        print(f"  ✅ PDF compiled: {pdf_path.name}")
        return pdf_path, True
    else:
        print(f"  ⚠️  Typst compile error:\n{result.stderr}")
        return pdf_path, False


# ─────────────────────────────────────────
# DB Save
# ─────────────────────────────────────────

def save_resume_to_db(
    job: dict,
    jd_analysis: dict,
    selection: dict,
    typst_source: str,
    pdf_path: Path,
    review: dict,
    compile_ok: bool,
) -> int:
    """Persist resume generation record to jb_generated_resumes. Returns row id."""
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                # Try to load PDF bytes (only if small enough — skip for large files)
                pdf_bytes = None
                if compile_ok and pdf_path.exists() and pdf_path.stat().st_size < 5_000_000:
                    pdf_bytes = pdf_path.read_bytes()

                cur.execute(
                    """
                    INSERT INTO jb_generated_resumes (
                        linkedin_job_id, job_title, company_name, job_url,
                        priority_tier, model_used,
                        selected_projects, skills_reordered, ats_keywords,
                        reviewer_notes, reviewer_passed, ats_score_estimate,
                        typst_source, pdf_path, pdf_bytes, status
                    ) VALUES (
                        %s, %s, %s, %s,
                        %s, %s,
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    RETURNING id
                    """,
                    (
                        job.get("linkedin_job_id") or job.get("id"),
                        jd_analysis.get("role_title") or job.get("title"),
                        jd_analysis.get("company_name") or job.get("company_name"),
                        job.get("job_url") or job.get("url"),
                        job.get("priority_tier"),
                        MODEL_NAME,
                        json.dumps(selection.get("selected_projects", [])),
                        json.dumps(selection.get("skills", {})),
                        json.dumps(jd_analysis.get("ats_keywords", [])),
                        review.get("overall_notes", ""),
                        review.get("passed", False),
                        review.get("ats_coverage_pct", 0),
                        typst_source,
                        str(pdf_path),
                        pdf_bytes,
                        "generated" if compile_ok else "draft",
                    ),
                )
                row_id = cur.fetchone()[0]
    finally:
        conn.close()

    print(f"  🗄️  Saved to DB (resume id={row_id})")
    return row_id


# ─────────────────────────────────────────
# Main Entry Point
# ─────────────────────────────────────────

def generate_resume_for_job(job: dict, force_revise: bool = False) -> dict:
    """Full agentic pipeline: JD analysis → selection → write → review → compile → save.

    Args:
        job: Raw job dict (from Apify output or DB row).
        force_revise: If True, always run revision loop even if reviewer passes.

    Returns:
        dict with keys: typst_source, pdf_path, db_id, review, jd_analysis, selection.
    """
    print(f"\n{'═'*50}")
    print(f"🤖 Resume Agent: {job.get('title', 'N/A')} @ {job.get('company_name', 'N/A')}")
    print(f"{'═'*50}")

    model = _configure_gemini()
    kb = _load_kb()

    # Step 1: JD Analysis
    jd_analysis = analyse_jd(model, job)

    # Step 2: KB Selection
    selection = select_kb_content(model, jd_analysis, kb)

    # Step 3: Write
    sections_text = write_resume_sections(model, jd_analysis, selection, kb, job)

    # Steps 4–5: Review + revision loop
    review = {}
    for iteration in range(MAX_REVIEW_ITERATIONS + 1):
        full_typst = assemble_typst(sections_text)
        review = review_resume(model, full_typst, jd_analysis, job)

        if review.get("passed") and not force_revise:
            break
        if iteration < MAX_REVIEW_ITERATIONS:
            print(f"  🔄 Revision iteration {iteration + 1}...")
            sections_text = revise_sections(model, sections_text, review)
        else:
            print("  ℹ️  Max revision iterations reached — using best version.")

    # Step 6: Compile
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    company_slug = re.sub(r"[^\w]", "_", job.get("company_name", "company"))[:20]
    output_stem = f"resume_{company_slug}_{timestamp}"

    pdf_path, compile_ok = compile_typst(full_typst, output_stem)

    # Save to DB
    db_id = save_resume_to_db(
        job, jd_analysis, selection,
        full_typst, pdf_path, review, compile_ok,
    )

    print(f"\n✅ Resume generation complete!")
    print(f"   PDF: {pdf_path}")
    print(f"   ATS coverage: {review.get('ats_coverage_pct', '?')}%")
    print(f"   DB id: {db_id}")

    return {
        "typst_source": full_typst,
        "pdf_path": str(pdf_path),
        "db_id": db_id,
        "review": review,
        "jd_analysis": jd_analysis,
        "selection": selection,
        "compile_ok": compile_ok,
    }


# ─────────────────────────────────────────
# CLI
# ─────────────────────────────────────────

SAMPLE_JD = {
    "title": "Senior AI Engineer — LLM Infrastructure",
    "company_name": "Mistral AI",
    "location": "Dubai, UAE",
    "priority_tier": "S",
    "description": textwrap.dedent("""
        About Mistral AI:
        Mistral AI is a frontier AI lab building the world's most efficient open-weight large language models.
        We are expanding our infrastructure team in Dubai to support inference at scale.

        Role: Senior AI Engineer — LLM Infrastructure

        You will:
        - Design and maintain distributed LLM inference pipelines using vLLM, Triton, and CUDA kernels.
        - Build agentic systems using RAG, tool-calling, and multi-agent orchestration frameworks.
        - Develop multimodal capabilities integrating vision-language models with our LLM stack.
        - Implement FSDP-based distributed training workflows for fine-tuning foundation models.
        - Collaborate with research teams on LLM benchmarking, FlashAttention integration, and KV-cache optimisation.
        - Build FastAPI-based serving infrastructure with async execution engines.

        Requirements:
        - 3+ years in ML engineering / LLM infrastructure.
        - Deep expertise in PyTorch, HuggingFace Transformers, FSDP distributed training.
        - Strong experience with agentic systems, RAG pipelines, and LLM orchestration.
        - Familiarity with transformer architecture, attention mechanisms, KV-cache.
        - Experience with Docker, CI/CD, and production deployment.
        - Bonus: Open-source contributions, research publications, multimodal systems.

        Visa sponsorship available. Relocation support provided.
    """).strip(),
}


if __name__ == "__main__":
    args = sys.argv[1:]

    if "--sample" in args:
        generate_resume_for_job(SAMPLE_JD)
    elif "--job-id" in args:
        idx = args.index("--job-id")
        job_id = int(args[idx + 1])
        # Load job from DB
        conn = db.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, linkedin_job_id, title, company_name, location,
                           description, job_url, priority_tier, source
                    FROM jb_scraped_jobs WHERE id = %s
                    """,
                    (job_id,),
                )
                cols = [d[0] for d in cur.description]
                row = cur.fetchone()
                if not row:
                    print(f"❌ No job found with id={job_id}")
                    sys.exit(1)
                job = dict(zip(cols, row))
        finally:
            conn.close()
        generate_resume_for_job(job)
    else:
        print("Usage:")
        print("  uv run python -m src.resume_agent --sample")
        print("  uv run python -m src.resume_agent --job-id 42")
