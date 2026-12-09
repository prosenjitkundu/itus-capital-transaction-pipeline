"""Read-side queries for the API and the business report."""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload

from app.models import Client, DataQualityIssue, Distributor, Transaction
from app.schemas import (
    ClientTransactionHistory,
    DataQualityIssueOut,
    DistributorSummary,
    NegativeFlowDistributor,
    NegativeFlowsReport,
    RedeemingClient,
    TransactionHistoryItem,
)


ZERO = Decimal("0")


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    last_day = monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def latest_month_in_data(db: Session) -> tuple[int, int] | None:
    """
    Prefer the latest trade month inside the stated May–Oct 2026 window so a
    single corrupt future-dated row cannot redefine "this month".
    """
    from app.services.cleaning import DATA_WINDOW_END, DATA_WINDOW_START

    latest = db.scalar(
        select(func.max(Transaction.trade_date)).where(
            Transaction.trade_date >= DATA_WINDOW_START,
            Transaction.trade_date <= DATA_WINDOW_END,
        )
    )
    if latest is None:
        latest = db.scalar(select(func.max(Transaction.trade_date)))
    if latest is None:
        return None
    return latest.year, latest.month


def distributor_summary(db: Session) -> list[DistributorSummary]:
    buy_sum = func.coalesce(
        func.sum(case((Transaction.transaction_type == "BUY", Transaction.total_value), else_=0)),
        0,
    )
    sell_sum = func.coalesce(
        func.sum(case((Transaction.transaction_type == "SELL", Transaction.total_value), else_=0)),
        0,
    )
    client_count = func.count(func.distinct(Client.client_id))

    stmt = (
        select(
            Distributor.name.label("distributor"),
            client_count.label("client_count"),
            buy_sum.label("invested"),
            sell_sum.label("redeemed"),
        )
        .join(Client, Client.distributor_id == Distributor.id)
        .outerjoin(Transaction, Transaction.client_id == Client.client_id)
        .group_by(Distributor.id, Distributor.name)
        .order_by(Distributor.name)
    )

    rows = db.execute(stmt).all()
    results: list[DistributorSummary] = []
    for row in rows:
        invested = Decimal(str(row.invested))
        redeemed = Decimal(str(row.redeemed))
        net = invested - redeemed
        results.append(
            DistributorSummary(
                distributor=row.distributor,
                client_count=row.client_count,
                total_invested_value=invested,
                total_current_value=net,
                net_flows=net,
            )
        )
    return results


def client_transaction_history(db: Session, client_id: str) -> ClientTransactionHistory | None:
    client = db.scalar(
        select(Client)
        .options(joinedload(Client.distributor))
        .where(Client.client_id == client_id)
    )
    if client is None:
        return None

    txns = db.scalars(
        select(Transaction)
        .options(joinedload(Transaction.stock))
        .where(Transaction.client_id == client_id)
        .order_by(Transaction.trade_date, Transaction.id)
    ).all()

    running = ZERO
    items: list[TransactionHistoryItem] = []
    for txn in txns:
        if txn.transaction_type == "BUY":
            running += Decimal(str(txn.total_value))
        else:
            running -= Decimal(str(txn.total_value))
        items.append(
            TransactionHistoryItem(
                transaction_id=txn.transaction_id,
                trade_date=txn.trade_date,
                stock_code=txn.stock_code,
                stock_name=txn.stock.stock_name,
                transaction_type=txn.transaction_type,
                quantity=txn.quantity,
                price_per_unit=txn.price_per_unit,
                total_value=txn.total_value,
                running_portfolio_value=running,
            )
        )

    return ClientTransactionHistory(
        client_id=client.client_id,
        client_name=client.name,
        fund_type=client.fund_type,
        distributor=client.distributor.name,
        transactions=items,
    )


def data_quality_report(db: Session) -> list[DataQualityIssueOut]:
    rows = db.scalars(
        select(DataQualityIssue).order_by(DataQualityIssue.source_row, DataQualityIssue.id)
    ).all()
    return [DataQualityIssueOut.model_validate(r) for r in rows]


def negative_flows_report(
    db: Session,
    *,
    year: int | None = None,
    month: int | None = None,
) -> NegativeFlowsReport:
    """
    Answer: which distributors had net negative flows this month,
    and which of their clients redeemed?

    "This month" defaults to the latest month present in the loaded data
    (October 2026 for the sample file), since the feed has no current-calendar
    month when reviewed after the sample window.
    """
    if year is None or month is None:
        latest = latest_month_in_data(db)
        if latest is None:
            return NegativeFlowsReport(
                month="n/a",
                period_start=date.today(),
                period_end=date.today(),
                distributors_with_negative_flows=[],
                summary="No transactions loaded.",
            )
        year, month = latest

    start, end = _month_bounds(year, month)
    month_label = f"{year:04d}-{month:02d}"

    buy_sum = func.coalesce(
        func.sum(case((Transaction.transaction_type == "BUY", Transaction.total_value), else_=0)),
        0,
    )
    sell_sum = func.coalesce(
        func.sum(case((Transaction.transaction_type == "SELL", Transaction.total_value), else_=0)),
        0,
    )

    dist_stmt = (
        select(
            Distributor.id,
            Distributor.name,
            buy_sum.label("purchases"),
            sell_sum.label("redemptions"),
        )
        .join(Client, Client.distributor_id == Distributor.id)
        .join(Transaction, Transaction.client_id == Client.client_id)
        .where(Transaction.trade_date >= start, Transaction.trade_date <= end)
        .group_by(Distributor.id, Distributor.name)
        .having(sell_sum > buy_sum)
        .order_by((buy_sum - sell_sum), Distributor.name)
    )
    negative_dists = db.execute(dist_stmt).all()

    report_rows: list[NegativeFlowDistributor] = []
    for dist in negative_dists:
        client_stmt = (
            select(
                Client.client_id,
                Client.name,
                Client.fund_type,
                func.sum(Transaction.total_value).label("redemption_value"),
                func.count(Transaction.id).label("redemption_count"),
            )
            .join(Transaction, Transaction.client_id == Client.client_id)
            .where(
                Client.distributor_id == dist.id,
                Transaction.transaction_type == "SELL",
                Transaction.trade_date >= start,
                Transaction.trade_date <= end,
            )
            .group_by(Client.client_id, Client.name, Client.fund_type)
            .order_by(func.sum(Transaction.total_value).desc())
        )
        clients = [
            RedeemingClient(
                client_id=c.client_id,
                client_name=c.name,
                fund_type=c.fund_type,
                redemption_value=Decimal(str(c.redemption_value)),
                redemption_count=c.redemption_count,
            )
            for c in db.execute(client_stmt).all()
        ]
        purchases = Decimal(str(dist.purchases))
        redemptions = Decimal(str(dist.redemptions))
        report_rows.append(
            NegativeFlowDistributor(
                distributor=dist.name,
                net_flow=purchases - redemptions,
                purchase_value=purchases,
                redemption_value=redemptions,
                redeeming_clients=clients,
            )
        )

    if not report_rows:
        summary = f"No distributors had net negative flows in {month_label}."
    else:
        names = ", ".join(r.distributor for r in report_rows)
        summary = (
            f"{len(report_rows)} distributor(s) had net negative flows in {month_label}: {names}."
        )

    return NegativeFlowsReport(
        month=month_label,
        period_start=start,
        period_end=end,
        distributors_with_negative_flows=report_rows,
        summary=summary,
    )


def format_negative_flows_text(report: NegativeFlowsReport) -> str:
    """Plain-language report for non-engineering readers."""
    lines = [
        "Net Negative Flows Report",
        "=========================",
        f"Period: {report.period_start.isoformat()} → {report.period_end.isoformat()} ({report.month})",
        "",
        report.summary,
        "",
    ]
    if not report.distributors_with_negative_flows:
        return "\n".join(lines)

    for dist in report.distributors_with_negative_flows:
        lines.append(f"Distributor: {dist.distributor}")
        lines.append(f"  Purchases:    ₹{dist.purchase_value:,.2f}")
        lines.append(f"  Redemptions:  ₹{dist.redemption_value:,.2f}")
        lines.append(f"  Net flow:     ₹{dist.net_flow:,.2f}")
        lines.append("  Clients who redeemed:")
        if not dist.redeeming_clients:
            lines.append("    (none)")
        for client in dist.redeeming_clients:
            lines.append(
                f"    • {client.client_name} ({client.client_id}, {client.fund_type}) — "
                f"₹{client.redemption_value:,.2f} across {client.redemption_count} redemption(s)"
            )
        lines.append("")
    return "\n".join(lines)
