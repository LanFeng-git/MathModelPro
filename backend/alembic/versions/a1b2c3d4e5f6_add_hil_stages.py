"""add hil_stages to tasks

Revision ID: a1b2c3d4e5f6
Revises: f2a7c9d1e4b5
Create Date: 2026-12-19 23:00:00
"""

import contextlib
from collections.abc import Sequence

from sqlalchemy.exc import OperationalError

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = "f2a7c9d1e4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Update schema."""
    with contextlib.suppress(OperationalError):
        op.execute("ALTER TABLE tasks ADD COLUMN hil_stages JSON DEFAULT '[]'")


def downgrade() -> None:
    """Downgrade schema."""
    with contextlib.suppress(OperationalError):
        op.drop_column("tasks", "hil_stages")
