import hashlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class UtcDateTime(TypeDecorator):
    """SQLite は TZ を保持しないため、UTC の naive 値で保存し、読み出し時に UTC を付ける。"""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("タイムゾーン付きの datetime を指定してください")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    # Alembic で制約名を安定させる（SQLite の batch mode で必要）
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {datetime: UtcDateTime}


class FeedGroup(Base):
    """フィードのグループ。フィードと同じくGUIで管理するデータ（設定ファイルでは扱わない）。"""

    __tablename__ = "feed_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    # 並び順（現状の表示は名前順。将来の並べ替え用）
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    feeds: Mapped[list["Feed"]] = relationship(back_populates="group", passive_deletes=True)


class Feed(Base):
    __tablename__ = "feeds"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(2048), unique=True)
    # NULL の場合は設定 feed.fetch_interval_minutes を使う
    fetch_interval_minutes: Mapped[int | None] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_fetched_at: Mapped[datetime | None]
    # 最終取得の成否。未取得は NULL
    last_fetch_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_fetch_error: Mapped[str | None] = mapped_column(Text)
    # 条件付きGET用。次回取得時に If-None-Match / If-Modified-Since として送る
    etag: Mapped[str | None] = mapped_column(String(512))
    last_modified: Mapped[str | None] = mapped_column(String(128))
    # 所属グループ。NULL は未分類。グループを削除すると NULL に戻る
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("feed_groups.id", ondelete="SET NULL"), index=True
    )

    group: Mapped[FeedGroup | None] = relationship(back_populates="feeds")
    articles: Mapped[list["Article"]] = relationship(
        back_populates="feed", cascade="all, delete-orphan", passive_deletes=True
    )


def make_guid(guid: str | None, url: str | None, title: str, published_at: datetime | None) -> str:
    """記事の同一性キーを返す。GUID → URL → タイトル+公開日時のハッシュの順でフォールバックする。"""
    if guid:
        return guid
    if url:
        return "url:" + hashlib.sha256(url.encode()).hexdigest()
    basis = f"{title}\n{published_at.isoformat() if published_at else ''}"
    return "title:" + hashlib.sha256(basis.encode()).hexdigest()


class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (
        # 同一記事の二重登録を防ぐ
        UniqueConstraint("feed_id", "guid", name="uq_articles_feed_id_guid"),
        Index("ix_articles_published_at", "published_at"),
        Index("ix_articles_feed_id_published_at", "feed_id", "published_at"),
        Index("ix_articles_is_read_published_at", "is_read", "published_at"),
        Index("ix_articles_is_marked_published_at", "is_marked", "published_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    feed_id: Mapped[int] = mapped_column(ForeignKey("feeds.id", ondelete="CASCADE"))
    # フィードのGUID。無い場合は make_guid() のフォールバック値
    guid: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(2048))
    # 本文または要約（フィードが提供するもの）
    content: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None]
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    read_at: Mapped[datetime | None]
    # マーク（ブックマーク）。既読/未読とは独立。マーク済みは保存期間による削除の対象外
    is_marked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    marked_at: Mapped[datetime | None]
    # 言語判定の結果（ja / other）。NULL は未判定（翻訳機能の追加前に保存した記事）
    language: Mapped[str | None] = mapped_column(String(8))
    # 日本語訳。原文（title / content）は変更せず、翻訳は別列に持つ。未翻訳は NULL
    title_ja: Mapped[str | None] = mapped_column(Text)
    content_ja: Mapped[str | None] = mapped_column(Text)
    translated_at: Mapped[datetime | None]
    # 本文が長いため先頭のみ翻訳した
    translation_truncated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    feed: Mapped[Feed] = relationship(back_populates="articles")


class Interest(Base):
    """興味情報（キーワード・トピックの自由記述）。設定ではなくGUIで管理するユーザーのデータ。"""

    __tablename__ = "interests"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 前後の空白を除いた本文。改行は保持する
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class ArticleFeedback(Base):
    """記事への「興味あり/なし」。記事1件につき最新の判定1行。

    学習用の履歴として残すため、記事が削除されても行は消さず article_id を NULL にする。
    表示用に記事タイトル・URL・フィード名のスナップショットを持つ。
    """

    __tablename__ = "article_feedbacks"
    __table_args__ = (
        Index("ix_article_feedbacks_updated_at", "updated_at"),
        CheckConstraint("value IN ('interested', 'not_interested')", name="value"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int | None] = mapped_column(
        ForeignKey("articles.id", ondelete="SET NULL"), unique=True
    )
    # interested / not_interested
    value: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # 判定日時（反対の判定に変えると更新される）
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    article_title: Mapped[str] = mapped_column(Text)
    # 日本語訳のタイトル。未翻訳は NULL
    article_title_ja: Mapped[str | None] = mapped_column(Text)
    article_url: Mapped[str | None] = mapped_column(String(2048))
    feed_name: Mapped[str] = mapped_column(String(255))


class ArticleRecommendation(Base):
    """記事のおすすめスコア。記事1件につき最新の採点1行。

    記事から派生するデータなので、記事が保存期間で削除されたら一緒に消す
    （フィードバックと違いスナップショットは持たない）。
    """

    __tablename__ = "article_recommendations"
    __table_args__ = (
        Index("ix_article_recommendations_scored_at", "scored_at"),
        CheckConstraint("score >= 0 AND score <= 100", name="score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"), unique=True
    )
    # 0〜100 の整数
    score: Mapped[int] = mapped_column(Integer)
    # AIが付けた理由（1〜2文）
    reason: Mapped[str] = mapped_column(Text)
    scored_at: Mapped[datetime] = mapped_column(default=utcnow)
    # 採点に使った興味コンテキストの SHA-256（16進64文字）。現在値と異なれば「古い」スコア
    context_hash: Mapped[str] = mapped_column(String(64))


# スコアの高い順に並べるためのインデックス
Index("ix_article_recommendations_score", ArticleRecommendation.score.desc())


class SummaryArticle(Base):
    """サマリと元記事の関連。"""

    __tablename__ = "summary_articles"

    summary_id: Mapped[int] = mapped_column(
        ForeignKey("summaries.id", ondelete="CASCADE"), primary_key=True
    )
    # 記事が保存期間で削除されても、サマリ側の関連のみ消える
    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class SummaryGroup(Base):
    """サマリ用グループ。グループごとにサマリを生成する。GUIで管理するデータ。"""

    __tablename__ = "summary_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    members: Mapped[list["SummaryGroupMember"]] = relationship(
        back_populates="summary_group", passive_deletes=True
    )


class SummaryGroupMember(Base):
    """サマリ用グループの登録内容。フィードグループか単体フィードのどちらか一方を登録する。

    同じフィードグループ・フィードは1つのサマリ用グループにしか登録できない（UNIQUE）。
    """

    __tablename__ = "summary_group_members"
    __table_args__ = (
        CheckConstraint(
            "(feed_group_id IS NOT NULL AND feed_id IS NULL)"
            " OR (feed_group_id IS NULL AND feed_id IS NOT NULL)",
            name="target",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    summary_group_id: Mapped[int] = mapped_column(
        ForeignKey("summary_groups.id", ondelete="CASCADE"), index=True
    )
    feed_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("feed_groups.id", ondelete="CASCADE"), unique=True
    )
    feed_id: Mapped[int | None] = mapped_column(
        ForeignKey("feeds.id", ondelete="CASCADE"), unique=True
    )

    summary_group: Mapped[SummaryGroup] = relationship(back_populates="members")


class Summary(Base):
    __tablename__ = "summaries"
    __table_args__ = (Index("ix_summaries_period_start", "period_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    period_start: Mapped[datetime]
    period_end: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # 生成前・失敗時は NULL
    body: Mapped[str | None] = mapped_column(Text)
    # pending / running / succeeded / failed / rate_limited（利用制限で生成できなかった）
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    # NULL は「その他」（どのサマリ用グループにも属さないフィード）のサマリ
    summary_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("summary_groups.id", ondelete="SET NULL"), index=True
    )
    # 生成時のグループ名。グループを削除してもサマリを残し、元のグループ名を表示するために持つ。
    # summary_group_id が NULL でこの値がある場合は「削除したグループのサマリ」
    # （「その他」の履歴にだけ出す）
    summary_group_name: Mapped[str | None] = mapped_column(String(255))

    articles: Mapped[list[Article]] = relationship(secondary="summary_articles")


class SummaryPromptVersion(Base):
    """サマリ作成プロンプト（基本部分）の版。設定ではなくGUIで管理するユーザーのデータ。

    追記のみで更新しない。最新の1件が現在の有効版で、1件も無いときは同梱のデフォルトを使う。
    """

    __tablename__ = "summary_prompt_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Investigation(Base):
    """記事に対する調査指示。1記事に複数、調査指示1件につき1行。

    AIが調査依頼のGitHub issueの案を作り、承認されたら設定のリポジトリにissueを作成する。
    記事から派生する記録なので、記事が保存期間で削除されたら一緒に消す。
    """

    __tablename__ = "investigations"
    __table_args__ = (Index("ix_investigations_article_id_created_at", "article_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    # ユーザーが入力した調査内容
    instruction: Mapped[str] = mapped_column(Text)
    # drafting / drafted / creating / created / failed / cancelled
    status: Mapped[str] = mapped_column(String(16), default="drafting", server_default="drafting")
    # AIが作ったissueの案
    draft_title: Mapped[str | None] = mapped_column(Text)
    draft_body: Mapped[str | None] = mapped_column(Text)
    # 作成後のissue
    issue_number: Mapped[int | None] = mapped_column(Integer)
    issue_url: Mapped[str | None] = mapped_column(String(2048))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AiJob(Base):
    __tablename__ = "ai_jobs"
    __table_args__ = (Index("ix_ai_jobs_status_created_at", "status", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # 例: summary / translate_article
    kind: Mapped[str] = mapped_column(String(32))
    # pending / running / succeeded / failed
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    input: Mapped[Any | None] = mapped_column(JSON)
    result: Mapped[Any | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
