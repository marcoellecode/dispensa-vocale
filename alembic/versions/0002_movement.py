"""Storico dei movimenti (v1.4)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15

La ricostruzione dei movimenti passati non avviene qui ma all'avvio
(`history.ensure_reconstructed`), una sola volta.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "movement",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("product.id", ondelete="SET NULL"), nullable=True),
        sa.Column("product_name", sa.String(), nullable=False),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("batch.id", ondelete="SET NULL"), nullable=True),
        sa.Column("quantity", sa.Float(), nullable=True),
        sa.Column("unit", sa.String(), nullable=True),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("reconstructed", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.create_index("ix_movement_at", "movement", ["at"])
    op.create_index("ix_movement_product_at", "movement", ["product_id", "at"])


def downgrade() -> None:
    op.drop_index("ix_movement_product_at", table_name="movement")
    op.drop_index("ix_movement_at", table_name="movement")
    op.drop_table("movement")
