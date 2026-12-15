"""Modello dati (SQLAlchemy 2). Schema allineato al §6 della specifica."""

from __future__ import annotations

import json
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Category(Base):
    __tablename__ = "category"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    icon: Mapped[str] = mapped_column(String, nullable=False)
    alert_days: Mapped[str] = mapped_column(Text, nullable=False)  # JSON "[3,1]"
    default_shelf_days: Mapped[int | None] = mapped_column(Integer)

    products: Mapped[list[Product]] = relationship(back_populates="category")

    @property
    def alert_days_list(self) -> list[int]:
        return json.loads(self.alert_days)


class Product(Base):
    __tablename__ = "product"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    category_id: Mapped[int] = mapped_column(ForeignKey("category.id"), nullable=False)
    default_unit: Mapped[str] = mapped_column(String, nullable=False, server_default="pz", default="pz")
    alert_days: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.current_timestamp())

    category: Mapped[Category] = relationship(back_populates="products")
    batches: Mapped[list[Batch]] = relationship(back_populates="product")
    aliases: Mapped[list[ProductAlias]] = relationship(back_populates="product", cascade="all, delete-orphan")

    @property
    def alert_days_list(self) -> list[int] | None:
        return json.loads(self.alert_days) if self.alert_days else None


class ProductAlias(Base):
    __tablename__ = "product_alias"

    alias: Mapped[str] = mapped_column(String, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id", ondelete="CASCADE"), nullable=False)

    product: Mapped[Product] = relationship(back_populates="aliases")


class Draft(Base):
    __tablename__ = "draft"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    input_type: Mapped[str] = mapped_column(String, nullable=False)
    audio_path: Mapped[str | None] = mapped_column(Text)
    transcript: Mapped[str | None] = mapped_column(Text)
    items: Mapped[str | None] = mapped_column(Text)
    telegram_message_id: Mapped[int | None] = mapped_column(Integer)
    stt_model: Mapped[str | None] = mapped_column(String)
    llm_model: Mapped[str | None] = mapped_column(String)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.current_timestamp())

    @property
    def items_list(self) -> list[dict]:
        return json.loads(self.items) if self.items else []

    @items_list.setter
    def items_list(self, value: list[dict]) -> None:
        self.items = json.dumps(value, ensure_ascii=False)


class Batch(Base):
    __tablename__ = "batch"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_batch_quantity_nonneg"),
        Index("ix_batch_active_expiry", "status", "expiry_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"), nullable=False)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String, nullable=False)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    expiry_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0", default=False)
    purchased_at: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="active", default="active")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)
    draft_id: Mapped[str | None] = mapped_column(ForeignKey("draft.id"))

    product: Mapped[Product] = relationship(back_populates="batches")


class Movement(Base):
    """Storico: ogni aggiunta, consumo, scarto, correzione o eliminazione (dalla 1.4).

    Nome del prodotto copiato al momento del movimento, così lo storico resta leggibile
    anche dopo un'eliminazione (prodotto e lotto diventano NULL).
    """

    __tablename__ = "movement"
    __table_args__ = (
        Index("ix_movement_at", "at"),
        Index("ix_movement_product_at", "product_id", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("product.id", ondelete="SET NULL"))
    product_name: Mapped[str] = mapped_column(String, nullable=False)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("batch.id", ondelete="SET NULL"))
    quantity: Mapped[float | None] = mapped_column(Float)
    unit: Mapped[str | None] = mapped_column(String)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str | None] = mapped_column(String)
    note: Mapped[str | None] = mapped_column(Text)
    reconstructed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0", default=False)

    product: Mapped[Product | None] = relationship()


class NotificationLog(Base):
    __tablename__ = "notification_log"

    batch_id: Mapped[int] = mapped_column(ForeignKey("batch.id", ondelete="CASCADE"), primary_key=True)
    threshold: Mapped[int] = mapped_column(Integer, primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class Snooze(Base):
    __tablename__ = "snooze"

    batch_id: Mapped[int] = mapped_column(ForeignKey("batch.id", ondelete="CASCADE"), primary_key=True)
    until_date: Mapped[date] = mapped_column(Date, nullable=False)


class Setting(Base):
    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
