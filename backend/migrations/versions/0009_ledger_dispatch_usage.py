"""Data layer v0.3: hash-chained receipt ledger and dispatch state machine (from VNX orchestration),
conversation lineage and per-model usage (from Hermes Agent's session store), and missing indexes.

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

GENESIS = "0" * 64


def upgrade() -> None:
    # ---------------------------------------------------------------- conversations: lineage + totals
    # Plain ALTER TABLE ADD COLUMN only. A batch (copy-and-move) rebuild of `conversations` would
    # DROP the table, and with foreign_keys=ON that cascades and deletes every message.
    op.execute("ALTER TABLE conversations ADD COLUMN parent_conversation_id INTEGER "
               "REFERENCES conversations(id) ON DELETE SET NULL")
    op.add_column("conversations", sa.Column("forked_from_message_id", sa.Integer(), nullable=True))
    op.add_column("conversations", sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("conversations", sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("conversations", sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("conversations", sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("conversations", sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("conversations", sa.Column("last_activity_at", sa.DateTime(), nullable=True))
    op.create_index("ix_conversations_parent_conversation_id", "conversations", ["parent_conversation_id"])
    op.create_index("ix_conversations_updated_at", "conversations", ["updated_at"])
    # backfill the running totals from the rows that exist
    op.execute("""
        UPDATE conversations SET
          message_count = (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = conversations.id),
          last_activity_at = COALESCE((SELECT MAX(created_at) FROM messages m
                                       WHERE m.conversation_id = conversations.id), updated_at)
    """)

    op.add_column("messages", sa.Column("token_count", sa.Integer(), nullable=True))

    op.create_table(
        "conversation_usage",
        sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversations.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("model", sa.String(200), primary_key=True),
        sa.Column("calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("first_seen", sa.DateTime(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=False),
    )

    # ---------------------------------------------------------------- dispatches
    op.create_table(
        "dispatches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dispatch_id", sa.String(64), nullable=False, unique=True),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        sa.Column("instruction", sa.Text(), nullable=False, server_default=""),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("parent_dispatch_id", sa.String(64), nullable=True),
        sa.Column("state", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lease_seconds", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("progress", sa.String(300), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("state IN ('queued','running','stalled','completed','failed','cancelled')",
                           name="ck_dispatches_state"),
    )
    op.create_index("ix_dispatches_kind", "dispatches", ["kind"])
    op.create_index("ix_dispatches_state", "dispatches", ["state"])
    op.create_index("ix_dispatches_parent_dispatch_id", "dispatches", ["parent_dispatch_id"])

    # ---------------------------------------------------------------- receipt ledger
    op.create_table(
        "ledger_receipts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("ts", sa.String(32), nullable=False),
        sa.Column("event_type", sa.String(60), nullable=False),
        sa.Column("dispatch_id", sa.String(64), nullable=True),
        sa.Column("actor", sa.String(100), nullable=False, server_default="system"),
        sa.Column("agent_id", sa.Integer(), nullable=True),
        sa.Column("provider", sa.String(100), nullable=True),
        sa.Column("model", sa.String(200), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False, server_default=""),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False, unique=True),
        sa.CheckConstraint("decision IN ('accept','investigate','reject')", name="ck_ledger_decision"),
    )
    op.create_index("ix_ledger_receipts_ts", "ledger_receipts", ["ts"])
    op.create_index("ix_ledger_receipts_event_type", "ledger_receipts", ["event_type"])
    op.create_index("ix_ledger_receipts_dispatch_id", "ledger_receipts", ["dispatch_id"])
    # Append-only, enforced by the database itself.
    op.execute("""
        CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger_receipts
        BEGIN SELECT RAISE(ABORT, 'ledger_receipts is append-only'); END
    """)
    op.execute("""
        CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger_receipts
        BEGIN SELECT RAISE(ABORT, 'ledger_receipts is append-only'); END
    """)

    # ---------------------------------------------------------------- indexes the hot paths were missing
    op.create_index("ix_audit_logs_category_ts", "audit_logs", ["category", "ts"])
    op.create_index("ix_tool_executions_task_id", "tool_executions", ["task_id"])
    op.create_index("ix_agent_config_versions_agent_id", "agent_config_versions", ["agent_id"])
    op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])


def downgrade() -> None:
    for idx, table in (("ix_user_sessions_expires_at", "user_sessions"),
                       ("ix_agent_config_versions_agent_id", "agent_config_versions"),
                       ("ix_tool_executions_task_id", "tool_executions"),
                       ("ix_audit_logs_category_ts", "audit_logs")):
        op.drop_index(idx, table_name=table)
    op.execute("DROP TRIGGER IF EXISTS ledger_no_update")
    op.execute("DROP TRIGGER IF EXISTS ledger_no_delete")
    op.drop_table("ledger_receipts")
    op.drop_table("dispatches")
    op.drop_table("conversation_usage")
    # ALTER TABLE DROP COLUMN (SQLite >= 3.35), never a table rebuild (see upgrade). The
    # parent_conversation_id column stays: SQLite cannot drop a column with a REFERENCES clause
    # without a rebuild, and an unused nullable column is harmless.
    op.execute("ALTER TABLE messages DROP COLUMN token_count")
    op.drop_index("ix_conversations_updated_at", table_name="conversations")
    op.drop_index("ix_conversations_parent_conversation_id", table_name="conversations")
    for col in ("last_activity_at", "output_tokens", "input_tokens", "message_count", "archived", "pinned",
                "forked_from_message_id"):
        op.execute(f"ALTER TABLE conversations DROP COLUMN {col}")
