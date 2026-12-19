"""add quality_report to tasks

Revision ID: 8c4f2a9d1b30
Revises: cb12fd76113e
Create Date: 2026-12-19 21:40:00
"""

import contextlib
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8c4f2a9d1b30"
down_revision: str | Sequence[str] | None = "cb12fd76113e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Update schema."""
    # 旧库可能已由 init_db 的幂等迁移添加该列；表尚未创建时也由 create_all 兜底
    with contextlib.suppress(OperationalError):
        op.add_column("tasks", sa.Column("quality_report", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with contextlib.suppress(OperationalError):
        op.drop_column("tasks", "quality_report")
