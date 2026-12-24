"""Resellers use their Discord invite's code on the website too.

Discord picks invite codes, so replacing a deleted invite changes the code.
`old_codes` keeps the earlier ones counting. Additive: one nullable column.
Resellers made before this had a code of their own; it becomes an old code.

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
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("resellers")}
    if "old_codes" not in columns:
        op.add_column("resellers", sa.Column("old_codes", sa.JSON(), nullable=True))
    resellers = sa.table(
        "resellers",
        sa.column("id", sa.String),
        sa.column("code", sa.String),
        sa.column("discord_invite_code", sa.String),
        sa.column("old_codes", sa.JSON(none_as_null=True)),
    )
    c = resellers.c
    stale = sa.select(c.id, c.code, c.discord_invite_code).where(
        c.discord_invite_code.is_not(None), c.discord_invite_code != c.code, c.old_codes.is_(sa.null())
    )
    bind = op.get_bind()
    for row in bind.execute(stale).all():
        bind.execute(
            resellers.update().where(c.id == row.id).values(code=row.discord_invite_code, old_codes=[row.code])
        )


def downgrade() -> None:
    op.drop_column("resellers", "old_codes")
