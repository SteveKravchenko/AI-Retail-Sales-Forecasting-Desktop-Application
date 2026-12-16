"""SQLAlchemy ORM models.

The schema targets MySQL 8 (InnoDB, utf8mb4) and also runs on SQLite, which
is used by the automated test-suite and for quick local development.
A hand-written MySQL DDL that mirrors these models lives in
``backend/sql/schema.mysql.sql``.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# BIGINT primary keys on MySQL, INTEGER on SQLite (needed for rowid auto-increment).
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")
LongText = Text().with_variant(mysql.LONGTEXT(), "mysql")

ALL_SCOPE = ""  # scope value meaning "all products / all categories"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255))
    original_filename: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_rows: Mapped[int] = mapped_column(Integer, default=0)
    product_count: Mapped[int] = mapped_column(Integer, default=0)
    category_count: Mapped[int] = mapped_column(Integer, default=0)
    date_min: Mapped[date] = mapped_column(Date)
    date_max: Mapped[date] = mapped_column(Date)
    total_units: Mapped[float] = mapped_column(Float, default=0.0)
    column_mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    preprocessing: Mapped[dict] = mapped_column(JSON, default=dict)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    records: Mapped[list[SalesRecord]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan", passive_deletes=True
    )
    monthly: Mapped[list[MonthlySales]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan", passive_deletes=True
    )
    models: Mapped[list[TrainedModel]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan", passive_deletes=True
    )
    forecasts: Mapped[list[Forecast]] = relationship(
        back_populates="dataset", cascade="all, delete-orphan", passive_deletes=True
    )


class SalesRecord(Base):
    __tablename__ = "sales_records"
    __table_args__ = (Index("ix_sales_records_dataset_date", "dataset_id", "sale_date"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("datasets.id", ondelete="CASCADE"), index=False)
    sale_date: Mapped[date] = mapped_column(Date)
    product: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    units: Mapped[float] = mapped_column(Float)
    revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    event_label: Mapped[str | None] = mapped_column(String(20), nullable=True)
    event_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    dataset: Mapped[Dataset] = relationship(back_populates="records")


class MonthlySales(Base):
    """Monthly aggregate per dataset and scope (all products or one category)."""

    __tablename__ = "monthly_sales"
    __table_args__ = (UniqueConstraint("dataset_id", "scope", "month", name="uq_monthly_scope_month"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("datasets.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(255), default=ALL_SCOPE)
    month: Mapped[date] = mapped_column(Date)
    units: Mapped[float] = mapped_column(Float, default=0.0)
    revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    record_count: Mapped[int] = mapped_column(Integer, default=0)
    promo_intensity: Mapped[float] = mapped_column(Float, default=0.0)
    disruption_intensity: Mapped[float] = mapped_column(Float, default=0.0)
    holiday_intensity: Mapped[float] = mapped_column(Float, default=0.0)

    dataset: Mapped[Dataset] = relationship(back_populates="monthly")


class TrainedModel(Base):
    __tablename__ = "trained_models"
    __table_args__ = (Index("ix_trained_models_dataset_scope", "dataset_id", "scope"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("datasets.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(255), default=ALL_SCOPE)
    engine: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="trained")
    use_llm_features: Mapped[bool] = mapped_column(Boolean, default=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    regressor_profile: Mapped[dict] = mapped_column(JSON, default=dict)
    training_start: Mapped[date] = mapped_column(Date)
    training_end: Mapped[date] = mapped_column(Date)
    training_months: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    model_payload: Mapped[str | None] = mapped_column(LongText, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    dataset: Mapped[Dataset] = relationship(back_populates="models")
    forecasts: Mapped[list[Forecast]] = relationship(
        back_populates="model", cascade="all, delete-orphan", passive_deletes=True
    )


class Forecast(Base):
    __tablename__ = "forecasts"
    __table_args__ = (Index("ix_forecasts_created", "created_at"),)

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("datasets.id", ondelete="CASCADE"))
    model_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("trained_models.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(255), default=ALL_SCOPE)
    start_month: Mapped[date] = mapped_column(Date)
    horizon_months: Mapped[int] = mapped_column(Integer)
    total_predicted: Mapped[float] = mapped_column(Float, default=0.0)
    engine: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    dataset: Mapped[Dataset] = relationship(back_populates="forecasts")
    model: Mapped[TrainedModel] = relationship(back_populates="forecasts")
    points: Mapped[list[ForecastPoint]] = relationship(
        back_populates="forecast",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ForecastPoint.month",
    )


class ForecastPoint(Base):
    __tablename__ = "forecast_points"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    forecast_id: Mapped[int] = mapped_column(BigIntPK, ForeignKey("forecasts.id", ondelete="CASCADE"))
    month: Mapped[date] = mapped_column(Date)
    predicted: Mapped[float] = mapped_column(Float)
    lower: Mapped[float] = mapped_column(Float)
    upper: Mapped[float] = mapped_column(Float)
    actual: Mapped[float | None] = mapped_column(Float, nullable=True)

    forecast: Mapped[Forecast] = relationship(back_populates="points")


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
