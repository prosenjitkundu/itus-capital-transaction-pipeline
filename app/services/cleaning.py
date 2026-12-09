"""
CSV cleaning / normalisation for client transactions.

Every decision is recorded as a DataQualityIssue-shaped dict so the ingest
pipeline can persist a full audit trail.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any


# Dataset cover window from the brief. Used to disambiguate day/month order
# and to flag dates that land outside the expected period.
DATA_WINDOW_START = date(2026, 5, 1)
DATA_WINDOW_END = date(2026, 10, 31)

# Anand Rathi appears under two spellings in the feed.
DISTRIBUTOR_ALIASES = {
    "A. Rathi Wealth": "Anand Rathi Wealth",
    "A Rathi Wealth": "Anand Rathi Wealth",
}

TRANSACTION_TYPE_MAP = {
    "BUY": "BUY",
    "PURCHASE": "BUY",
    "SELL": "SELL",
    "REDEMPTION": "SELL",
}

MISSING_CLIENT_TOKENS = {"", "NULL", "N/A", "NONE", "NA", "-"}


@dataclass
class QualityIssue:
    source_row: int
    transaction_id: str | None
    problem: str
    action: str
    severity: str = "warning"


@dataclass
class CleanRow:
    source_row: int
    transaction_id: str
    trade_date: date
    client_id: str
    client_name: str
    fund_type: str
    distributor: str
    stock_code: str
    stock_name: str
    transaction_type: str  # BUY | SELL
    quantity: Decimal
    price_per_unit: Decimal
    total_value: Decimal
    issues: list[QualityIssue] = field(default_factory=list)


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _strip(value: Any) -> str:
    return str(value or "").strip()


def parse_date(raw: str, source_row: int, txn_id: str) -> tuple[date | None, list[QualityIssue]]:
    """
    Accept YYYY-MM-DD, DD/MM/YYYY, MM/DD/YYYY, DD-MM-YYYY, MM-DD-YYYY.

    Preference order for ambiguous numeric dates (both parts <= 12):
      1. day-first (DD/MM) — Indian market convention for this dataset
      2. month-first, only if day-first falls outside May–Oct 2026 and
         month-first falls inside
    """
    issues: list[QualityIssue] = []
    text = _strip(raw)
    if not text:
        issues.append(
            QualityIssue(source_row, txn_id, "Missing date", "Row rejected", "error")
        )
        return None, issues

    # ISO first
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
        if parsed < DATA_WINDOW_START or parsed > DATA_WINDOW_END:
            issues.append(
                QualityIssue(
                    source_row,
                    txn_id,
                    f"Date {parsed.isoformat()} outside May–Oct 2026 window",
                    "Kept as-is; flagged for review",
                    "warning",
                )
            )
        return parsed, issues
    except ValueError:
        pass

    for sep in ("/", "-"):
        if sep not in text:
            continue
        parts = text.split(sep)
        if len(parts) != 3:
            continue
        try:
            a, b, c = (int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            continue

        year = c if c >= 100 else 2000 + c

        def in_window(d: date) -> bool:
            return DATA_WINDOW_START <= d <= DATA_WINDOW_END

        candidates: list[tuple[str, date]] = []
        # Unequivocal cases
        if a > 12 and b <= 12:
            candidates.append(("day-first", date(year, b, a)))
        elif b > 12 and a <= 12:
            candidates.append(("month-first", date(year, a, b)))
        else:
            # Ambiguous: both parts could be month or day
            day_first = date(year, b, a)
            month_first = date(year, a, b)
            if in_window(day_first) and not in_window(month_first):
                candidates.append(("day-first (window)", day_first))
            elif in_window(month_first) and not in_window(day_first):
                candidates.append(("month-first (window)", month_first))
            else:
                # Default to Indian day-first convention
                candidates.append(("day-first (convention)", day_first))
                if day_first != month_first:
                    issues.append(
                        QualityIssue(
                            source_row,
                            txn_id,
                            f"Ambiguous date '{text}' — could be "
                            f"{day_first.isoformat()} or {month_first.isoformat()}",
                            f"Interpreted as {day_first.isoformat()} using DD/MM convention",
                            "warning",
                        )
                    )

        if candidates:
            label, parsed = candidates[0]
            if "convention" not in label and "window" in label:
                issues.append(
                    QualityIssue(
                        source_row,
                        txn_id,
                        f"Ambiguous date '{text}' resolved via data-window fit",
                        f"Interpreted as {parsed.isoformat()} ({label})",
                        "info",
                    )
                )
            if parsed < DATA_WINDOW_START or parsed > DATA_WINDOW_END:
                issues.append(
                    QualityIssue(
                        source_row,
                        txn_id,
                        f"Date {parsed.isoformat()} outside May–Oct 2026 window",
                        "Kept as-is; flagged for review",
                        "warning",
                    )
                )
            return parsed, issues

    issues.append(
        QualityIssue(
            source_row, txn_id, f"Unparseable date '{text}'", "Row rejected", "error"
        )
    )
    return None, issues


def normalise_distributor(raw: str) -> tuple[str, bool]:
    name = _strip(raw)
    aliased = DISTRIBUTOR_ALIASES.get(name, name)
    return aliased, aliased != name


def normalise_transaction_type(raw: str) -> tuple[str | None, bool]:
    key = _strip(raw).upper()
    mapped = TRANSACTION_TYPE_MAP.get(key)
    return mapped, mapped is not None and mapped != key


def build_client_lookup(raw_rows: list[dict[str, str]]) -> dict[tuple[str, str, str], str]:
    """
    Map (client_name, fund_type, distributor) -> client_id from rows that
    already have a usable client_id. Used to backfill blanks.
    """
    lookup: dict[tuple[str, str, str], str] = {}
    for row in raw_rows:
        cid = _strip(row.get("client_id", ""))
        if cid.upper() in MISSING_CLIENT_TOKENS:
            continue
        key = (
            _strip(row.get("client_name", "")),
            _strip(row.get("fund_type", "")).upper(),
            normalise_distributor(row.get("distributor", ""))[0],
        )
        lookup[key] = cid
    return lookup


def clean_row(
    raw: dict[str, str],
    source_row: int,
    client_lookup: dict[tuple[str, str, str], str],
) -> tuple[CleanRow | None, list[QualityIssue]]:
    issues: list[QualityIssue] = []
    txn_id = _strip(raw.get("transaction_id", "")) or None

    if not txn_id:
        issues.append(
            QualityIssue(source_row, None, "Missing transaction_id", "Row rejected", "error")
        )
        return None, issues

    trade_date, date_issues = parse_date(raw.get("date", ""), source_row, txn_id)
    issues.extend(date_issues)
    if trade_date is None:
        return None, issues

    client_name = _strip(raw.get("client_name", ""))
    if client_name != str(raw.get("client_name", "")):
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                "Leading/trailing whitespace in client_name",
                "Trimmed",
                "info",
            )
        )

    fund_type = _strip(raw.get("fund_type", "")).upper()
    if fund_type not in {"PMS", "AIF"}:
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"Unexpected fund_type '{fund_type}'",
                "Row rejected",
                "error",
            )
        )
        return None, issues

    distributor, aliased = normalise_distributor(raw.get("distributor", ""))
    if str(raw.get("distributor", "")) != str(raw.get("distributor", "")).strip():
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                "Leading/trailing whitespace in distributor",
                "Trimmed",
                "info",
            )
        )
    if aliased:
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"Distributor alias '{_strip(raw.get('distributor', ''))}'",
                f"Normalised to '{distributor}'",
                "info",
            )
        )
    if not distributor:
        issues.append(
            QualityIssue(source_row, txn_id, "Missing distributor", "Row rejected", "error")
        )
        return None, issues

    client_id = _strip(raw.get("client_id", ""))
    if client_id.upper() in MISSING_CLIENT_TOKENS:
        key = (client_name, fund_type, distributor)
        inferred = client_lookup.get(key)
        if inferred:
            issues.append(
                QualityIssue(
                    source_row,
                    txn_id,
                    f"Missing/invalid client_id '{raw.get('client_id', '')}'",
                    f"Inferred as '{inferred}' from name + fund_type + distributor",
                    "warning",
                )
            )
            client_id = inferred
        else:
            issues.append(
                QualityIssue(
                    source_row,
                    txn_id,
                    f"Missing/invalid client_id '{raw.get('client_id', '')}' "
                    "and could not infer from other rows",
                    "Row rejected",
                    "error",
                )
            )
            return None, issues

    stock_code = _strip(raw.get("stock_code", "")).upper()
    stock_name = _strip(raw.get("stock_name", ""))
    if not stock_code:
        issues.append(
            QualityIssue(source_row, txn_id, "Missing stock_code", "Row rejected", "error")
        )
        return None, issues

    txn_type, type_aliased = normalise_transaction_type(raw.get("transaction_type", ""))
    if txn_type is None:
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"Unknown transaction_type '{raw.get('transaction_type', '')}'",
                "Row rejected",
                "error",
            )
        )
        return None, issues
    if type_aliased:
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"Transaction type alias '{_strip(raw.get('transaction_type', ''))}'",
                f"Normalised to '{txn_type}'",
                "info",
            )
        )

    try:
        quantity = Decimal(_strip(raw.get("quantity", "")))
        price = Decimal(_strip(raw.get("price_per_unit", "")))
        total = Decimal(_strip(raw.get("total_value", "")))
    except (InvalidOperation, TypeError):
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                "Non-numeric quantity / price / total_value",
                "Row rejected",
                "error",
            )
        )
        return None, issues

    if quantity == 0 or price <= 0:
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"Invalid quantity/price (qty={quantity}, price={price})",
                "Row rejected",
                "error",
            )
        )
        return None, issues

    if quantity < 0:
        # Sign belongs on transaction_type, not on quantity. Magnitude kept.
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"Negative quantity ({quantity}) on {txn_type}",
                "Took absolute value; transaction_type kept as source of truth for direction",
                "warning",
            )
        )
        quantity = abs(quantity)
        total = abs(total)

    expected = _money(quantity * price)
    observed = _money(abs(total))
    if observed != expected:
        issues.append(
            QualityIssue(
                source_row,
                txn_id,
                f"total_value {observed} != quantity × price ({expected})",
                f"Recalculated total_value to {expected}",
                "warning",
            )
        )
        total = expected
    else:
        total = expected

    cleaned = CleanRow(
        source_row=source_row,
        transaction_id=txn_id,
        trade_date=trade_date,
        client_id=client_id,
        client_name=client_name,
        fund_type=fund_type,
        distributor=distributor,
        stock_code=stock_code,
        stock_name=stock_name,
        transaction_type=txn_type,
        quantity=quantity,
        price_per_unit=price,
        total_value=total,
        issues=list(issues),
    )
    return cleaned, issues
