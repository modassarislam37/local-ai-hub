"""Cloud providers (keychain secrets) and orchestrator routes.

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("providers") as b:
        b.add_column(sa.Column("has_secret", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("is_cloud", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("api_keys") as b:
        b.add_column(sa.Column("allow_cloud", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "model_routes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("strategy", sa.String(length=20), nullable=False),
        sa.Column("targets", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )


def downgrade() -> None:
    op.drop_table("model_routes")
    with op.batch_alter_table("api_keys") as b:
        b.drop_column("allow_cloud")
    with op.batch_alter_table("providers") as b:
        b.drop_column("is_cloud")
        b.drop_column("has_secret")
