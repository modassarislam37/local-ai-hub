"""Embeddings for semantic search, per-key daily usage and spending limits.

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # plain ADD COLUMN, never a table rebuild (see 0009 for why)
    op.add_column("api_keys", sa.Column("daily_token_limit", sa.Integer(), nullable=True))
    op.create_table(
        "api_key_usage_daily",
        sa.Column("api_key_id", sa.Integer(), sa.ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("alerted", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "embeddings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("ref_id", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("dim", sa.Integer(), nullable=False),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("kind", "ref_id", "model"),
    )
    op.create_index("ix_embeddings_ref_id", "embeddings", ["ref_id"])
    # a deleted memory takes its vector with it
    op.execute("""
        CREATE TRIGGER embeddings_memory_ad AFTER DELETE ON memory_records BEGIN
          DELETE FROM embeddings WHERE kind = 'memory' AND ref_id = old.id;
        END
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS embeddings_memory_ad")
    op.drop_table("embeddings")
    op.drop_table("api_key_usage_daily")
    op.execute("ALTER TABLE api_keys DROP COLUMN daily_token_limit")
