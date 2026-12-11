"""サマリ作成プロンプトの版（summary_prompt_versions）を追加

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-12 12:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "summary_prompt_versions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_summary_prompt_versions")),
    )


def downgrade() -> None:
    op.drop_table("summary_prompt_versions")
