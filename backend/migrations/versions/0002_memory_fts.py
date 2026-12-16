"""FTS5 full-text index over memory records and messages.

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # External-content FTS5 table kept in sync with memory_records via triggers.
    op.execute(
        """
        CREATE VIRTUAL TABLE memory_fts USING fts5(
            title, content, tags, content='memory_records', content_rowid='id',
            tokenize='porter unicode61'
        )
        """
    )
    op.execute(
        """
        CREATE TRIGGER memory_ai AFTER INSERT ON memory_records BEGIN
          INSERT INTO memory_fts(rowid, title, content, tags)
          VALUES (new.id, new.title, new.content, new.tags);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER memory_ad AFTER DELETE ON memory_records BEGIN
          INSERT INTO memory_fts(memory_fts, rowid, title, content, tags)
          VALUES ('delete', old.id, old.title, old.content, old.tags);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER memory_au AFTER UPDATE OF title, content, tags ON memory_records BEGIN
          INSERT INTO memory_fts(memory_fts, rowid, title, content, tags)
          VALUES ('delete', old.id, old.title, old.content, old.tags);
          INSERT INTO memory_fts(rowid, title, content, tags)
          VALUES (new.id, new.title, new.content, new.tags);
        END
        """
    )
    # Same for chat messages so past conversations are searchable.
    op.execute(
        """
        CREATE VIRTUAL TABLE message_fts USING fts5(
            content, content='messages', content_rowid='id', tokenize='porter unicode61'
        )
        """
    )
    op.execute(
        """
        CREATE TRIGGER message_ai AFTER INSERT ON messages BEGIN
          INSERT INTO message_fts(rowid, content) VALUES (new.id, new.content);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER message_ad AFTER DELETE ON messages BEGIN
          INSERT INTO message_fts(message_fts, rowid, content) VALUES ('delete', old.id, old.content);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER message_au AFTER UPDATE OF content ON messages BEGIN
          INSERT INTO message_fts(message_fts, rowid, content) VALUES ('delete', old.id, old.content);
          INSERT INTO message_fts(rowid, content) VALUES (new.id, new.content);
        END
        """
    )


def downgrade() -> None:
    for trig in ("memory_ai", "memory_ad", "memory_au", "message_ai", "message_ad", "message_au"):
        op.execute(f"DROP TRIGGER IF EXISTS {trig}")
    op.execute("DROP TABLE IF EXISTS memory_fts")
    op.execute("DROP TABLE IF EXISTS message_fts")
