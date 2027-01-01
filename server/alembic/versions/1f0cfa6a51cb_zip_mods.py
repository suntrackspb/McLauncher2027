"""Scope extra mods and base JAR exclusions to one client ZIP."""

import sqlalchemy as sa
from alembic import op

revision = "1f0cfa6a51cb"
down_revision = "a6c74b2389da"


def upgrade() -> None:
    op.add_column("mods", sa.Column("client_side", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("mods", sa.Column("zip_mods_key", sa.String(64), nullable=True))
    op.create_index("uq_zip_mod_file", "mods", ["zip_mods_key", "file_name"], unique=True)
    op.create_table(
        "zip_exclusions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("zip_mods_key", sa.String(64), nullable=False),
        sa.Column("file_name", sa.String(256), nullable=False),
        sa.Column("client_side", sa.Boolean(), nullable=False),
        sa.Column("server_side", sa.Boolean(), nullable=False),
    )
    op.create_index("uq_zip_exclusion_file", "zip_exclusions", ["zip_mods_key", "file_name"], unique=True)


def downgrade() -> None:
    # Не превращаем дополнения отдельных архивов в обязательные моды всех профилей.
    op.execute("DELETE FROM mods WHERE zip_mods_key IS NOT NULL")
    op.drop_table("zip_exclusions")
    op.drop_index("uq_zip_mod_file", table_name="mods")
    op.drop_column("mods", "zip_mods_key")
    op.drop_column("mods", "client_side")
