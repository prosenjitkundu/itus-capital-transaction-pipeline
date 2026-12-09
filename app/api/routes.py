from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.schemas import (
    ClientTransactionHistory,
    DataQualityIssueOut,
    DistributorSummary,
    IngestResult,
    NegativeFlowsReport,
)
from app.services import ingest as ingest_service
from app.services import queries

router = APIRouter()


@router.post("/ingest", response_model=IngestResult, tags=["ingest"])
def run_ingest(db: Session = Depends(get_db)) -> IngestResult:
    """Reload the CSV into the database (idempotent full refresh)."""
    settings = get_settings()
    result = ingest_service.ingest_csv(db, settings.csv_path)
    return IngestResult(**result)


@router.get("/distributors/summary", response_model=List[DistributorSummary], tags=["reports"])
def get_distributor_summary(db: Session = Depends(get_db)) -> List[DistributorSummary]:
    """
    Per-distributor: client count, invested value, current (book) value, net flows.
    """
    return queries.distributor_summary(db)


@router.get(
    "/clients/{client_id}/transactions",
    response_model=ClientTransactionHistory,
    tags=["reports"],
)
def get_client_transactions(
    client_id: str, db: Session = Depends(get_db)
) -> ClientTransactionHistory:
    """Transaction history for a client with running portfolio value."""
    history = queries.client_transaction_history(db, client_id)
    if history is None:
        raise HTTPException(status_code=404, detail=f"Client '{client_id}' not found")
    return history


@router.get("/data-quality", response_model=List[DataQualityIssueOut], tags=["reports"])
def get_data_quality_report(db: Session = Depends(get_db)) -> List[DataQualityIssueOut]:
    """All data-quality issues found during the last ingest."""
    return queries.data_quality_report(db)


@router.get("/reports/negative-flows", response_model=NegativeFlowsReport, tags=["reports"])
def get_negative_flows(
    year: Optional[int] = Query(None, ge=2000, le=2100),
    month: Optional[int] = Query(None, ge=1, le=12),
    db: Session = Depends(get_db),
) -> NegativeFlowsReport:
    """
    Distributors with net negative flows in a given month, plus redeeming clients.

    Defaults to the latest month present in the dataset.
    """
    return queries.negative_flows_report(db, year=year, month=month)


@router.get(
    "/reports/negative-flows.txt",
    response_class=PlainTextResponse,
    tags=["reports"],
)
def get_negative_flows_text(
    year: Optional[int] = Query(None, ge=2000, le=2100),
    month: Optional[int] = Query(None, ge=1, le=12),
    db: Session = Depends(get_db),
) -> str:
    """Human-readable version of the negative-flows report."""
    report = queries.negative_flows_report(db, year=year, month=month)
    return queries.format_negative_flows_text(report)
