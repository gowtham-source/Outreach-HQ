"""Knowledgebase loader — reads structured JSON files for profile, skills, and search config."""

import json
from pathlib import Path

KB_DIR = Path(__file__).resolve().parent.parent / "knowledgebase"


def _load_json(filename: str) -> dict | list:
    filepath = KB_DIR / filename
    if not filepath.exists():
        raise FileNotFoundError(f"Knowledgebase file not found: {filepath}")
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(filename: str, data) -> None:
    filepath = KB_DIR / filename
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def ensure_dir(dir_path: str | Path) -> None:
    Path(dir_path).mkdir(parents=True, exist_ok=True)


def get_profile() -> dict:
    return _load_json("profile.json")


def get_skills() -> dict:
    return _load_json("skills.json")


def get_experience() -> dict:
    return _load_json("experience.json")


def get_projects_and_research() -> dict:
    return _load_json("projects_and_research.json")


def get_meta() -> dict:
    return _load_json("meta.json")


def get_job_search_config() -> dict:
    return _load_json("job_search_config.json")


def get_all_knowledge() -> dict:
    return {
        "profile": get_profile(),
        "skills": get_skills(),
        "experience": get_experience(),
        "projects_and_research": get_projects_and_research(),
        "meta": get_meta(),
        "job_search_config": get_job_search_config(),
    }