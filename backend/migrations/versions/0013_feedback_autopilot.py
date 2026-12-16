"""Chat feedback (👍/👎) and Autopilot model assignments.

Revision ID: 0013
Revises: 0012
"""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_feedback",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False,
                  unique=True),
        sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversations.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("provider", sa.String(200), nullable=False, server_default=""),
        sa.Column("model", sa.String(200), nullable=False, server_default=""),
        sa.Column("task_class", sa.String(30), nullable=False, server_default="general"),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_chat_feedback_conversation_id", "chat_feedback", ["conversation_id"])
    op.create_index("ix_chat_feedback_model", "chat_feedback", ["model"])
    op.create_index("ix_chat_feedback_task_class", "chat_feedback", ["task_class"])
    op.create_index("ix_chat_feedback_created_at", "chat_feedback", ["created_at"])
    op.create_table(
        "autopilot_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_class", sa.String(30), nullable=False),
        sa.Column("provider_id", sa.Integer(), sa.ForeignKey("providers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("program_id", sa.Integer(), sa.ForeignKey("training_programs.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="canary"),
        sa.Column("share", sa.Float(), nullable=False, server_default="0.2"),
        sa.Column("verdict", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_autopilot_assignments_task_class", "autopilot_assignments", ["task_class"])


def downgrade() -> None:
    op.drop_table("autopilot_assignments")
    op.drop_table("chat_feedback")
