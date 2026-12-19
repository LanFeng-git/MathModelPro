"""initial_schema

Revision ID: cb12fd76113e
Revises:
Create Date: 2026-06-11 19:05:10.400305

"""

import contextlib
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "cb12fd76113e"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # 确保 literature 列存在（新增于 2026-06-13）
    with contextlib.suppress(Exception):
        op.execute("ALTER TABLE tasks ADD COLUMN literature JSON DEFAULT '[]'")


def downgrade() -> None:
    """Downgrade schema."""
    # SQLite 不支持 DROP COLUMN，跳过
    pass
