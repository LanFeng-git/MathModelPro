"""add hil_enabled to tasks

Revision ID: f2a7c9d1e4b5
Revises: 8c4f2a9d1b30
Create Date: 2026-12-19 21:45:00
"""

import contextlib
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a7c9d1e4b5"
down_revision: str | Sequence[str] | None = "8c4f2a9d1b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Update schema."""
    with contextlib.suppress(OperationalError):
        op.add_column(
            "tasks",
            sa.Column("hil_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    """Downgrade schema."""
    with contextlib.suppress(OperationalError):
        op.drop_column("tasks", "hil_enabled")
