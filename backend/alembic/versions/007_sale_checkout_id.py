"""Add sales.checkout_id (peças fechadas juntas na tela Caixa)

Revision ID: 007
Revises: 006
Create Date: 2026-12-17 22:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "007"
down_revision: str | None = "006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sales", sa.Column("checkout_id", sa.String(36), nullable=True))
    op.create_index("ix_sales_checkout_id", "sales", ["checkout_id"])


def downgrade() -> None:
    op.drop_index("ix_sales_checkout_id", table_name="sales")
    op.drop_column("sales", "checkout_id")
