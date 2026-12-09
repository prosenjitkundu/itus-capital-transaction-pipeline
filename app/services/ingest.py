"""Load CSV → clean → persist into PostgreSQL with a data-quality audit log."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Client, DataQualityIssue, Distributor, Stock, Transaction
from app.services.cleaning import CleanRow, QualityIssue, build_client_lookup, clean_row

MISSING = {"", "NULL", "N/A", "NONE", "NA", "-"}


def _persist_issue(db: Session, issue: QualityIssue) -> None:
    db.add(
        DataQualityIssue(
            source_row=issue.source_row,
            transaction_id=issue.transaction_id,
            problem=issue.problem,
            action=issue.action,
            severity=issue.severity,
        )
    )


def _raw_completeness(raw: dict[str, str]) -> int:
    cid = (raw.get("client_id") or "").strip().upper()
    return 0 if cid in MISSING else 1


def _get_or_create_distributor(db: Session, name: str, cache: dict[str, Distributor]) -> Distributor:
    if name in cache:
        return cache[name]
    existing = db.scalar(select(Distributor).where(Distributor.name == name))
    if existing:
        cache[name] = existing
        return existing
    dist = Distributor(name=name)
    db.add(dist)
    db.flush()
    cache[name] = dist
    return dist


def _upsert_client(db: Session, row: CleanRow, distributor: Distributor, cache: dict[str, Client]) -> Client:
    if row.client_id in cache:
        return cache[row.client_id]
    existing = db.get(Client, row.client_id)
    if existing:
        cache[row.client_id] = existing
        return existing
    client = Client(
        client_id=row.client_id,
        name=row.client_name,
        fund_type=row.fund_type,
        distributor_id=distributor.id,
    )
    db.add(client)
    db.flush()
    cache[row.client_id] = client
    return client


def _upsert_stock(db: Session, code: str, name: str, cache: dict[str, Stock]) -> Stock:
    if code in cache:
        return cache[code]
    existing = db.get(Stock, code)
    if existing:
        cache[code] = existing
        return existing
    stock = Stock(stock_code=code, stock_name=name)
    db.add(stock)
    db.flush()
    cache[code] = stock
    return stock


def ingest_csv(db: Session, csv_path: str | Path, *, reset: bool = True) -> dict:
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path}")

    with path.open(newline="", encoding="utf-8") as fh:
        raw_rows = list(csv.DictReader(fh))

    if reset:
        db.execute(delete(Transaction))
        db.execute(delete(DataQualityIssue))
        db.execute(delete(Client))
        db.execute(delete(Stock))
        db.execute(delete(Distributor))
        db.flush()

    client_lookup = build_client_lookup(raw_rows)

    # transaction_id -> (completeness, CleanRow)
    winners: dict[str, tuple[int, CleanRow]] = {}
    seen_rows: dict[str, list[int]] = {}
    rejected = 0

    for idx, raw in enumerate(raw_rows, start=2):  # CSV line numbers (header = 1)
        cleaned, issues = clean_row(raw, idx, client_lookup)
        for issue in issues:
            _persist_issue(db, issue)

        if cleaned is None:
            rejected += 1
            continue

        seen_rows.setdefault(cleaned.transaction_id, []).append(idx)
        score = _raw_completeness(raw)
        prev = winners.get(cleaned.transaction_id)
        if prev is None:
            winners[cleaned.transaction_id] = (score, cleaned)
            continue

        prev_score, prev_row = prev
        if score > prev_score or (score == prev_score and cleaned.source_row < prev_row.source_row):
            winners[cleaned.transaction_id] = (score, cleaned)

    duplicates_dropped = 0
    for txn_id, rows in seen_rows.items():
        if len(rows) < 2:
            continue
        kept = winners[txn_id][1].source_row
        for row_num in rows:
            if row_num == kept:
                continue
            duplicates_dropped += 1
            _persist_issue(
                db,
                QualityIssue(
                    source_row=row_num,
                    transaction_id=txn_id,
                    problem=f"Duplicate transaction_id (also on rows {rows})",
                    action=f"Dropped; kept row {kept}",
                    severity="warning",
                ),
            )

    distributor_cache: dict[str, Distributor] = {}
    client_cache: dict[str, Client] = {}
    stock_cache: dict[str, Stock] = {}

    for _, cleaned in winners.values():
        distributor = _get_or_create_distributor(db, cleaned.distributor, distributor_cache)
        _upsert_client(db, cleaned, distributor, client_cache)
        _upsert_stock(db, cleaned.stock_code, cleaned.stock_name, stock_cache)
        db.add(
            Transaction(
                transaction_id=cleaned.transaction_id,
                trade_date=cleaned.trade_date,
                client_id=cleaned.client_id,
                stock_code=cleaned.stock_code,
                transaction_type=cleaned.transaction_type,
                quantity=cleaned.quantity,
                price_per_unit=cleaned.price_per_unit,
                total_value=cleaned.total_value,
                source_row=cleaned.source_row,
            )
        )

    db.commit()

    return {
        "source_rows": len(raw_rows),
        "loaded_transactions": len(winners),
        "rejected_rows": rejected,
        "duplicate_rows_dropped": duplicates_dropped,
        "quality_issues": db.scalar(select(func.count()).select_from(DataQualityIssue)) or 0,
        "distributors": db.scalar(select(func.count()).select_from(Distributor)) or 0,
        "clients": db.scalar(select(func.count()).select_from(Client)) or 0,
    }
