"""Curated shader and resource packs for a specific client installation."""

import sqlalchemy as sa
from alembic import op

revision = "8d34a2b17359"
down_revision = "1f0cfa6a51cb"


def upgrade() -> None:
    op.create_table(
        "packs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(512), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("recommended", sa.Boolean(), nullable=False),
        sa.Column("performance", sa.String(8), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("file_key", sa.String(512), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha512", sa.String(128), nullable=False),
        sa.Column("url", sa.String(2083), nullable=False),
        sa.Column("project_id", sa.String(64), nullable=True),
        sa.Column("version_id", sa.String(64), nullable=True),
        sa.UniqueConstraint("key", "kind", "file_key", name="uq_pack_file"),
        sa.UniqueConstraint("key", "kind", "sha512", name="uq_pack_content"),
        sa.UniqueConstraint("key", "kind", "project_id", name="uq_pack_project"),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    op.drop_table("packs")
