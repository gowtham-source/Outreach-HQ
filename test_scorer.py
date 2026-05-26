"""Quick smoke test for job_scorer.py — no API calls needed."""
from src.job_scorer import score_job, score_jobs, filter_for_next_stage, print_score_summary

SYNTHETIC_JOBS = [
    {
        "_source": "linkedin",
        "id": "1",
        "title": "Senior AI Engineer",
        "location": "Dubai, UAE",
        "description": (
            "We are an AI-native startup building agentic systems with RAG and multimodal LLMs. "
            "We use PyTorch, LangChain, HuggingFace, and FSDP. Series B funded. "
            "Visa sponsorship provided. 2+ years experience required. "
            "Open source contributions valued. Research culture."
        ),
        "salary": "AED 30,000 / month",
        "company_name": "DubaiAI Labs",
    },
    {
        "_source": "linkedin",
        "id": "2",
        "title": "ML Engineer",
        "location": "Berlin, Germany",
        "description": (
            "Join our foundation model team. We work on large language model pretraining. "
            "Experience: 3 years. Stack: PyTorch, Transformers, CUDA. "
            "Distributed training with FSDP. EU Blue Card supported."
        ),
        "salary": "€90,000 per year",
        "company_name": "German AI GmbH",
    },
    {
        "_source": "wellfound",
        "id": "3",
        "title": "Data Analyst",
        "location": "London, UK",
        "description": "Analyze business data and build dashboards. BI tools, SQL, Tableau.",
        "salary": "£55,000",
        "company_name": "BigCorp Ltd",
    },
    {
        "_source": "linkedin",
        "id": "4",
        "title": "LLM Engineer",
        "location": "Singapore",
        "description": (
            "Build inference pipelines for our LLM products. "
            "Deep learning, transformers, RAG pipelines. 5+ years required."
        ),
        "salary": None,
        "company_name": "SG AI Pte Ltd",
    },
    {
        "_source": "linkedin",
        "id": "5",
        "title": "AI Research Engineer",
        "location": "Remote",
        "description": (
            "Work on agentic systems, RAG, and multimodal models. "
            "Salary: $180,000/year. Visa sponsorship provided. "
            "arxiv publications preferred. Open source encouraged. "
            "1-2 years experience."
        ),
        "salary": "$180,000/year",
        "company_name": "US-based AI Corp",
        "company_linkedin_url": "linkedin.com/company/us-ai-corp",
    },
    {
        "_source": "linkedin",
        "id": "6",
        "title": "Senior ML Engineer",
        "location": "Vienna, Austria",
        "description": (
            "10+ years of experience required. Security clearance mandatory. "
            "Defense AI systems."
        ),
        "salary": "€120,000",
        "company_name": "Defense Corp",
    },
    {
        "_source": "linkedin",
        "id": "7",
        "title": "GenAI Developer",
        "location": "Amsterdam, Netherlands",
        "description": (
            "Build generative AI products. PyTorch, LangChain, HuggingFace. "
            "Seed-stage startup. 2 years experience. "
        ),
        "salary": "€75,000",
        "company_name": "Dutch GenAI BV",
    },
]

scored = score_jobs(SYNTHETIC_JOBS)
print_score_summary(scored)

print("─" * 70)
print("Full breakdown per job:")
for sj in scored:
    title = (sj.job.get("title") or "")[:35]
    loc   = (sj.job.get("location") or "")[:25]
    override = f" [override={sj.force_override}]" if sj.force_override else ""
    print(
        f"  [{sj.tier:4s}] {sj.composite:>3}pt  {title:<35} {loc:<25}"
        f"  R={sj.score_role} C={sj.score_country} S={sj.score_salary} Co={sj.score_company} E={sj.score_experience}"
        f"{override}"
    )

print()
qualifying = filter_for_next_stage(scored, min_tier="B")
print(f"✅ Qualifying for Phase 2+3 (>= B): {len(qualifying)} jobs")
for sj in qualifying:
    print(f"   [{sj.tier}] {sj.composite}pt  {sj.job.get('title')}  —  {sj.job.get('location')}")
