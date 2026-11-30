"""記事のおすすめスコア（article_recommendations）を追加

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30 18:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "article_recommendations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("scored_at", sa.DateTime(), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=False),
        # スコアは記事からの派生データなので、記事の削除（保存期間）と一緒に消す
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name=op.f("fk_article_recommendations_article_id_articles"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "score >= 0 AND score <= 100",
            name=op.f("ck_article_recommendations_score"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_article_recommendations")),
        sa.UniqueConstraint("article_id", name=op.f("uq_article_recommendations_article_id")),
    )
    op.create_index(
        "ix_article_recommendations_score",
        "article_recommendations",
        [sa.desc(sa.column("score"))],
        unique=False,
    )
    op.create_index(
        "ix_article_recommendations_scored_at",
        "article_recommendations",
        ["scored_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_article_recommendations_scored_at", table_name="article_recommendations")
    op.drop_index("ix_article_recommendations_score", table_name="article_recommendations")
    op.drop_table("article_recommendations")
