"""興味情報（interests）と記事へのフィードバック（article_feedbacks）を追加

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "interests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_interests")),
    )
    op.create_table(
        "article_feedbacks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=True),
        sa.Column("value", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("article_title", sa.Text(), nullable=False),
        sa.Column("article_title_ja", sa.Text(), nullable=True),
        sa.Column("article_url", sa.String(length=2048), nullable=True),
        sa.Column("feed_name", sa.String(length=255), nullable=False),
        # 記事が保存期間で削除されても、学習用の履歴は残す
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name=op.f("fk_article_feedbacks_article_id_articles"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "value IN ('interested', 'not_interested')",
            name=op.f("ck_article_feedbacks_value"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_article_feedbacks")),
        sa.UniqueConstraint("article_id", name=op.f("uq_article_feedbacks_article_id")),
    )
    op.create_index(
        "ix_article_feedbacks_updated_at", "article_feedbacks", ["updated_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_article_feedbacks_updated_at", table_name="article_feedbacks")
    op.drop_table("article_feedbacks")
    op.drop_table("interests")
