"""Settings: config.yaml for behaviour, .env for secrets."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or Path(os.environ.get("JOBPILOT_CONFIG", ROOT / "config.yaml"))
        with open(self.path, encoding="utf-8") as fh:
            self.raw: dict[str, Any] = yaml.safe_load(fh) or {}

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def path_of(self, dotted: str, default: str) -> Path:
        p = Path(self.get(dotted, default))
        return p if p.is_absolute() else ROOT / p

    # ---- secrets -------------------------------------------------------
    @property
    def gemini_keys(self) -> list[str]:
        keys: list[str] = []
        for raw in (os.environ.get("GEMINI_API_KEYS", ""), os.environ.get("GEMINI_API_KEY", ""),
                    os.environ.get("GEMINI_API_KEY_2", "")):
            for k in raw.split(","):
                k = k.strip()
                if k and not k.startswith("your_") and k not in keys:
                    keys.append(k)
        return keys

    @property
    def llm_models(self) -> list[str]:
        models = list(self.get("llm.models", []) or [])
        env_model = os.environ.get("GEMINI_MODEL", "").strip()
        if env_model and env_model not in models:
            models.insert(0, env_model)
        return models or ["gemini-2.5-flash"]

    @property
    def gmail_user(self) -> str:
        return os.environ.get("GMAIL_USER", "").strip()

    @property
    def gmail_app_password(self) -> str:
        return os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()

    # ---- candidate -----------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.path_of("storage.db_path", "data/jobpilot.sqlite3")

    @property
    def resume_dir(self) -> Path:
        return self.path_of("resume.output_dir", "output/resumes")


@lru_cache(maxsize=1)
def settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def master_resume() -> dict[str, Any]:
    path = settings().path_of("candidate.master_resume", "data/master_resume.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def reload() -> None:
    settings.cache_clear()
    master_resume.cache_clear()
