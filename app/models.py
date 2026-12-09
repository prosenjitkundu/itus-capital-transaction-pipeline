from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Distributor(Base):
    __tablename__ = "distributors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)

    clients: Mapped[List["Client"]] = relationship(back_populates="distributor")


class Client(Base):
    """
    A client account on the platform.

    client_id is the account identifier (PMS-xxx / AIF-xxx), not a person key.
    The same person may hold both a PMS and an AIF account.
    """

    __tablename__ = "clients"

    client_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    fund_type: Mapped[str] = mapped_column(String(8), nullable=False)  # PMS | AIF
    distributor_id: Mapped[int] = mapped_column(ForeignKey("distributors.id"), nullable=False)

    distributor: Mapped["Distributor"] = relationship(back_populates="clients")
    transactions: Mapped[List["Transaction"]] = relationship(back_populates="client")


class Stock(Base):
    __tablename__ = "stocks"

    stock_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    stock_name: Mapped[str] = mapped_column(String(128), nullable=False)

    transactions: Mapped[List["Transaction"]] = relationship(back_populates="stock")


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (UniqueConstraint("transaction_id", name="uq_transaction_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(32), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.client_id"), nullable=False)
    stock_code: Mapped[str] = mapped_column(ForeignKey("stocks.stock_code"), nullable=False)
    # Normalised to BUY (inflow) or SELL (outflow)
    transaction_type: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    price_per_unit: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    total_value: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    source_row: Mapped[int] = mapped_column(Integer, nullable=False)

    client: Mapped["Client"] = relationship(back_populates="transactions")
    stock: Mapped["Stock"] = relationship(back_populates="transactions")


class DataQualityIssue(Base):
    __tablename__ = "data_quality_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_row: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    transaction_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    problem: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="warning")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
