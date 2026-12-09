#!/usr/bin/env python3
"""CLI: create schema and load the CSV."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.database import SessionLocal, init_db
from app.services.ingest import ingest_csv


def main() -> None:
    settings = get_settings()
    init_db()
    db = SessionLocal()
    try:
        result = ingest_csv(db, settings.csv_path)
    finally:
        db.close()

    print("Ingest complete")
    for key, value in result.items():
        print(f"  {key}: {value}")


if __name__ == "__main__":
    main()
