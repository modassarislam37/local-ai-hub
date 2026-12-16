"""AI Training Center: programs (trainees), rounds, and judged lessons / exam questions.

Revision ID: 0011
Revises: 0010
"""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_programs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column("skills", sa.JSON(), nullable=False),
        sa.Column("trainee_model", sa.String(200), nullable=False, server_default=""),
        sa.Column("trainee_provider_id", sa.Integer(), sa.ForeignKey("providers.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("base_model", sa.String(300), nullable=False, server_default=""),
        sa.Column("output_name", sa.String(100), nullable=False, server_default=""),
        sa.Column("method", sa.String(20), nullable=False, server_default="lora"),
        sa.Column("teachers", sa.JSON(), nullable=False),
        sa.Column("judge", sa.JSON(), nullable=True),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="idle"),
        sa.Column("best_score", sa.Float(), nullable=True),
        sa.Column("current_model", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("method IN ('lora','dataset')", name="ck_training_method"),
    )
    op.create_table(
        "training_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("program_id", sa.Integer(), sa.ForeignKey("training_programs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("round", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(20), nullable=False, server_default="running"),
        sa.Column("phase", sa.String(20), nullable=False, server_default="curriculum"),
        sa.Column("dispatch_id", sa.String(64), nullable=True),
        sa.Column("focus", sa.JSON(), nullable=False),
        sa.Column("stats", sa.JSON(), nullable=False),
        sa.Column("scores_before", sa.JSON(), nullable=False),
        sa.Column("scores_after", sa.JSON(), nullable=False),
        sa.Column("model_trained", sa.String(200), nullable=True),
        sa.Column("log", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_training_runs_program_id", "training_runs", ["program_id"])
    op.create_table(
        "training_examples",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("program_id", sa.Integer(), sa.ForeignKey("training_programs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("training_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("skill", sa.String(200), nullable=False, server_default=""),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("response", sa.Text(), nullable=False),
        sa.Column("teacher", sa.String(200), nullable=False, server_default=""),
        sa.Column("split", sa.String(10), nullable=False, server_default="train"),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("verdict", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("judge_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("program_id", "content_hash"),
    )
    op.create_index("ix_training_examples_program_id", "training_examples", ["program_id"])


def downgrade() -> None:
    op.drop_table("training_examples")
    op.drop_table("training_runs")
    op.drop_table("training_programs")
