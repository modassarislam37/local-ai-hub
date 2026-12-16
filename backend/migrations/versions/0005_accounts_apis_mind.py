"""Accounts and login, agent-bound APIs with isolated data, and the Local Mind.

Revision ID: 0005
Revises: 0004

Columns on existing tables are added with plain ``ALTER TABLE ... ADD COLUMN`` (not batch
mode): batch mode rebuilds the table, which would drop the FTS5 triggers on
``memory_records`` and ``messages``.
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=300), nullable=False),
        sa.Column("is_admin", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_sessions_token_hash", "user_sessions", ["token_hash"], unique=True)

    for ddl in (
        "ALTER TABLE api_keys ADD COLUMN owner_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL",
        "ALTER TABLE api_keys ADD COLUMN agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL",
        "ALTER TABLE api_keys ADD COLUMN description TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE api_keys ADD COLUMN store_history BOOLEAN NOT NULL DEFAULT 1",
        "ALTER TABLE api_keys ADD COLUMN use_mind BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE conversations ADD COLUMN api_key_id INTEGER REFERENCES api_keys(id) ON DELETE CASCADE",
        "ALTER TABLE conversations ADD COLUMN session_key VARCHAR(200)",
        "ALTER TABLE memory_records ADD COLUMN api_key_id INTEGER REFERENCES api_keys(id) ON DELETE CASCADE",
    ):
        op.execute(ddl)
    op.create_index("ix_conversations_api_key_id", "conversations", ["api_key_id"])
    op.create_index("ix_memory_records_api_key_id", "memory_records", ["api_key_id"])

    op.create_table(
        "mind_examples",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("response", sa.Text(), nullable=False),
        sa.Column("source_type", sa.String(length=20), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("source_label", sa.String(length=200), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("distilled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_hash"),
    )
    op.create_table(
        "mind_merges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=20), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("source_label", sa.String(length=200), nullable=False),
        sa.Column("memories_added", sa.Integer(), nullable=False),
        sa.Column("examples_added", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "mind_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),  # distill | export | finetune
        sa.Column("status", sa.String(length=20), nullable=False),  # running | completed | failed | cancelled
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("log", sa.Text(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("mind_jobs")
    op.drop_table("mind_merges")
    op.drop_table("mind_examples")
    op.drop_index("ix_memory_records_api_key_id", "memory_records")
    op.drop_index("ix_conversations_api_key_id", "conversations")
    for table, col in (("memory_records", "api_key_id"), ("conversations", "session_key"),
                       ("conversations", "api_key_id"), ("api_keys", "use_mind"),
                       ("api_keys", "store_history"), ("api_keys", "description"),
                       ("api_keys", "agent_id"), ("api_keys", "owner_user_id")):
        op.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    op.drop_table("user_sessions")
    op.drop_table("users")
