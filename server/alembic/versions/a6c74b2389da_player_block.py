"""Allow administrators to manage accounts and registration."""

import sqlalchemy as sa
from alembic import op

revision = "a6c74b2389da"
down_revision = "f13c89a4e726"


def upgrade() -> None:
    table = op.create_table(
        "registration_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
    )
    op.bulk_insert(table, [{"id": 1, "enabled": True}])
    op.add_column("players", sa.Column("is_blocked", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_table("registration_settings")
    op.drop_column("players", "is_blocked")
