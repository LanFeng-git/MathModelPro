"""add versions to tasks

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-19 23:10:00
"""

import contextlib
from collections.abc import Sequence

from sqlalchemy.exc import OperationalError

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b2c3d4e5f6a7"
down_revision: str | Sequence[str] | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Update schema."""
    with contextlib.suppress(OperationalError):
        op.execute("ALTER TABLE tasks ADD COLUMN versions JSON DEFAULT '[]'")


def downgrade() -> None:
    """Downgrade schema."""
    with contextlib.suppress(OperationalError):
        op.drop_column("tasks", "versions")
