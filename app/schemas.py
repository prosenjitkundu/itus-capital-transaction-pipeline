from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class DistributorSummary(BaseModel):
    distributor: str
    client_count: int
    total_invested_value: Decimal = Field(
        description="Sum of BUY / PURCHASE total_value for the period"
    )
    total_current_value: Decimal = Field(
        description="Book value = invested − redemptions (transaction prices)"
    )
    net_flows: Decimal = Field(description="Purchases minus redemptions")


class TransactionHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    transaction_id: str
    trade_date: date
    stock_code: str
    stock_name: str
    transaction_type: str
    quantity: Decimal
    price_per_unit: Decimal
    total_value: Decimal
    running_portfolio_value: Decimal


class ClientTransactionHistory(BaseModel):
    client_id: str
    client_name: str
    fund_type: str
    distributor: str
    transactions: List[TransactionHistoryItem]


class DataQualityIssueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_row: int
    transaction_id: Optional[str]
    problem: str
    action: str
    severity: str
    created_at: Optional[datetime] = None


class IngestResult(BaseModel):
    source_rows: int
    loaded_transactions: int
    rejected_rows: int
    duplicate_rows_dropped: int
    quality_issues: int
    distributors: int
    clients: int


class RedeemingClient(BaseModel):
    client_id: str
    client_name: str
    fund_type: str
    redemption_value: Decimal
    redemption_count: int


class NegativeFlowDistributor(BaseModel):
    distributor: str
    net_flow: Decimal
    purchase_value: Decimal
    redemption_value: Decimal
    redeeming_clients: List[RedeemingClient]


class NegativeFlowsReport(BaseModel):
    month: str
    period_start: date
    period_end: date
    distributors_with_negative_flows: List[NegativeFlowDistributor]
    summary: str
