from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / "data" / "Supermarket_dataset_PAI_augmented.csv"
CATALOG = ROOT / "data" / "RAG_grocery_products.csv"


def configured_google_sheet() -> str:
    return (os.getenv("GOOGLE_SHEET_URL") or os.getenv("SHEET_URL", "")).strip()


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    secure_cookies: bool = False
    allow_registration: bool = True
    gemini_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    google_sheet_url: str = ""

    @classmethod
    def load(cls) -> Settings:
        load_dotenv(ROOT.parent / ".env")
        database_url = os.getenv("SUPABASE_DB_URL", "").strip()
        secret = os.getenv("PAI_SECRET_KEY", "").strip()
        if not database_url:
            raise RuntimeError("Set SUPABASE_DB_URL in the repository's .env file.")
        if len(secret.encode()) < 32:
            raise RuntimeError("Set PAI_SECRET_KEY to a random secret of at least 32 bytes.")
        return cls(
            database_url=database_url,
            secret_key=secret,
            secure_cookies=os.getenv("COOKIE_SECURE", "false").lower() == "true",
            allow_registration=os.getenv("ALLOW_REGISTRATION", "true").lower() == "true",
            gemini_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
            google_sheet_url=configured_google_sheet(),
        )
