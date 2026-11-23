"""add public company firmographic fields

Revision ID: 20261123firm
Revises: 3915b0b94fc3
Create Date: 2026-11-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261123firm"
down_revision: Union[str, Sequence[str], None] = "3915b0b94fc3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


FIRMOGRAPHIC_COLUMNS = (
    ("employee_count", sa.Integer(), True),
    ("employee_range", sa.String(length=80), True),
    ("annual_revenue", sa.String(length=120), True),
    ("founded_year", sa.Integer(), True),
    ("company_type", sa.String(length=120), True),
    ("headquarters", sa.String(length=500), True),
    ("firmographic_source", sa.String(length=120), True),
    ("firmographic_confidence", sa.Float(), True),
)


def upgrade() -> None:
    for table in ("leads", "website_enrichment_cache"):
        with op.batch_alter_table(table) as batch_op:
            for name, column_type, nullable in FIRMOGRAPHIC_COLUMNS:
                batch_op.add_column(sa.Column(name, column_type, nullable=nullable))


def downgrade() -> None:
    for table in ("website_enrichment_cache", "leads"):
        with op.batch_alter_table(table) as batch_op:
            for name, _, _ in reversed(FIRMOGRAPHIC_COLUMNS):
                batch_op.drop_column(name)
