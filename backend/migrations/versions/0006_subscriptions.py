"""Personal subscription providers (Claude Code / Codex CLIs): the account that connected one owns it.

Revision ID: 0006
Revises: 0005
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE providers ADD COLUMN owner_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL")


def downgrade() -> None:
    op.execute("ALTER TABLE providers DROP COLUMN owner_user_id")
