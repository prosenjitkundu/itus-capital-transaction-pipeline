#!/usr/bin/env python3
"""
Standalone business query:

  "Which distributors had net negative flows this month,
   and which of their clients redeemed?"

Prints a plain-English report to stdout.
Optional args: --year YYYY --month MM
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database import SessionLocal, init_db
from app.services.queries import format_negative_flows_text, negative_flows_report


def main() -> None:
    parser = argparse.ArgumentParser(description="Net negative flows report")
    parser.add_argument("--year", type=int, default=None)
    parser.add_argument("--month", type=int, default=None)
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        report = negative_flows_report(db, year=args.year, month=args.month)
        print(format_negative_flows_text(report))
    finally:
        db.close()


if __name__ == "__main__":
    main()
