"""サマリ用グループ（summary_groups / summary_group_members）を追加

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-07 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "summary_groups",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_summary_groups")),
        sa.UniqueConstraint("name", name=op.f("uq_summary_groups_name")),
    )
    op.create_table(
        "summary_group_members",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("summary_group_id", sa.Integer(), nullable=False),
        sa.Column("feed_group_id", sa.Integer(), nullable=True),
        sa.Column("feed_id", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "(feed_group_id IS NOT NULL AND feed_id IS NULL)"
            " OR (feed_group_id IS NULL AND feed_id IS NOT NULL)",
            name=op.f("ck_summary_group_members_target"),
        ),
        sa.ForeignKeyConstraint(
            ["summary_group_id"],
            ["summary_groups.id"],
            name=op.f("fk_summary_group_members_summary_group_id_summary_groups"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["feed_group_id"],
            ["feed_groups.id"],
            name=op.f("fk_summary_group_members_feed_group_id_feed_groups"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["feed_id"],
            ["feeds.id"],
            name=op.f("fk_summary_group_members_feed_id_feeds"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_summary_group_members")),
        sa.UniqueConstraint("feed_group_id", name=op.f("uq_summary_group_members_feed_group_id")),
        sa.UniqueConstraint("feed_id", name=op.f("uq_summary_group_members_feed_id")),
    )
    op.create_index(
        op.f("ix_summary_group_members_summary_group_id"),
        "summary_group_members",
        ["summary_group_id"],
        unique=False,
    )
    # 既存のサマリは NULL のまま（「その他」のサマリ＝これまでの全体サマリ）
    with op.batch_alter_table("summaries") as batch:
        batch.add_column(sa.Column("summary_group_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("summary_group_name", sa.String(length=255), nullable=True))
        batch.create_foreign_key(
            op.f("fk_summaries_summary_group_id_summary_groups"),
            "summary_groups",
            ["summary_group_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index(op.f("ix_summaries_summary_group_id"), ["summary_group_id"])


def downgrade() -> None:
    with op.batch_alter_table("summaries") as batch:
        batch.drop_index(op.f("ix_summaries_summary_group_id"))
        batch.drop_constraint(
            op.f("fk_summaries_summary_group_id_summary_groups"), type_="foreignkey"
        )
        batch.drop_column("summary_group_name")
        batch.drop_column("summary_group_id")
    op.drop_index(
        op.f("ix_summary_group_members_summary_group_id"), table_name="summary_group_members"
    )
    op.drop_table("summary_group_members")
    op.drop_table("summary_groups")
