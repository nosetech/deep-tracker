from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete

from deep_tracker.config import load_settings
from deep_tracker.db import (
    Article,
    ArticleFeedback,
    Feed,
    Interest,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.interest import (
    MAX_FEEDBACK_CHARS,
    MAX_FEEDBACKS,
    MAX_TITLE_CHARS,
    build_interest_context,
)

BASE = datetime(2026, 10, 1, tzinfo=UTC)
FEED_NAME = "AWS What's New"


@pytest.fixture
def session(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"db: {{path: {tmp_path / 'test.db'}}}\n", encoding="utf-8")
    settings = load_settings(cfg)
    upgrade_db(settings)
    engine = create_db_engine(settings.db.path)
    with make_session_factory(engine)() as s:
        yield s
    engine.dispose()


@pytest.fixture
def feed(session):
    f = Feed(name=FEED_NAME, url="https://aws.amazon.com/jp/about-aws/whats-new/recent/feed/")
    session.add(f)
    session.commit()
    return f


def add_interest(session, text, n=0):
    at = BASE + timedelta(minutes=n)
    session.add(Interest(text=text, created_at=at, updated_at=at))
    session.commit()


def add_feedback(
    session, n, value, *, title=None, title_ja=None, article=None, feed_name=FEED_NAME
):
    at = BASE + timedelta(hours=n)
    fb = ArticleFeedback(
        article_id=article.id if article else None,
        value=value,
        created_at=at,
        updated_at=at,
        article_title=f"Article {n}" if title is None else title,
        article_title_ja=title_ja,
        article_url=f"https://example.com/{n}",
        feed_name=feed_name,
    )
    session.add(fb)
    session.commit()
    return fb


def section(context: str, heading: str) -> str:
    """見出しの次の行から、次の見出し（または末尾）までの本文を返す。"""
    after = context.split(heading, 1)[1].split("\n", 1)[1]
    return after.split("\n### ", 1)[0].strip()


def test_empty_returns_empty_string(session):
    assert build_interest_context(session) == ""


def test_interests_and_feedbacks(session, feed):
    add_interest(session, "生成AI", 0)
    add_interest(session, "サーバーレス\n  Lambda", 1)
    add_feedback(session, 1, "interested", title="Old interested")
    add_feedback(session, 2, "not_interested", title="Not for me")
    add_feedback(session, 3, "interested", title="New interested")

    ctx = build_interest_context(session)

    assert section(ctx, "### 興味情報") == "- 生成AI\n- サーバーレス Lambda"
    assert section(ctx, "### 「興味あり」") == (
        f"- New interested（{FEED_NAME}）\n- Old interested（{FEED_NAME}）"
    )
    assert section(ctx, "### 「興味なし」") == f"- Not for me（{FEED_NAME}）"
    assert "$" not in ctx


def test_only_interests_marks_feedback_sections_empty(session):
    add_interest(session, "Kubernetes")
    ctx = build_interest_context(session)
    assert section(ctx, "### 興味情報") == "- Kubernetes"
    assert section(ctx, "### 「興味あり」") == "（なし）"
    assert section(ctx, "### 「興味なし」") == "（なし）"


def test_only_feedbacks_marks_interests_empty(session):
    add_feedback(session, 1, "not_interested")
    ctx = build_interest_context(session)
    assert section(ctx, "### 興味情報") == "（なし）"
    assert section(ctx, "### 「興味あり」") == "（なし）"
    assert section(ctx, "### 「興味なし」") == f"- Article 1（{FEED_NAME}）"


def test_includes_feedback_of_deleted_article(session, feed):
    article = Article(feed_id=feed.id, guid="g1", title="Kept in history", url="https://e.com/1")
    session.add(article)
    session.commit()
    fb_id = add_feedback(session, 1, "interested", title="Kept in history", article=article).id
    session.execute(delete(Article).where(Article.id == article.id))
    session.commit()
    session.expire_all()

    assert session.get(ArticleFeedback, fb_id).article_id is None
    ctx = build_interest_context(session)
    assert f"- Kept in history（{FEED_NAME}）" in ctx


def test_prefers_japanese_title(session, feed):
    article = Article(feed_id=feed.id, guid="g1", title="English", title_ja="最新の訳")
    session.add(article)
    session.commit()
    # 記事が残っていれば最新の日本語訳、削除済みならスナップショットの日本語訳
    add_feedback(session, 1, "interested", title="English", title_ja="古い訳", article=article)
    add_feedback(session, 2, "interested", title="Deleted", title_ja="削除済みの訳")
    # 記事は残っているが未翻訳なら、スナップショットの日本語訳
    untranslated = Article(feed_id=feed.id, guid="g3", title="Untranslated")
    session.add(untranslated)
    session.commit()
    add_feedback(
        session, 3, "interested", title="Untranslated", title_ja="当時の訳", article=untranslated
    )

    ctx = build_interest_context(session)
    assert "- 最新の訳（" in ctx
    assert "- 削除済みの訳（" in ctx
    assert "- 当時の訳（" in ctx
    assert "English" not in ctx
    assert "Untranslated" not in ctx


def test_empty_title_falls_back_to_url(session):
    add_feedback(session, 1, "interested", title="")
    fb = add_feedback(session, 2, "interested", title="  ")
    fb.article_url = None
    session.commit()
    lines = section(build_interest_context(session), "### 「興味あり」").splitlines()
    assert lines == [
        f"- （タイトルなし）（{FEED_NAME}）",
        f"- https://example.com/1（{FEED_NAME}）",
    ]


def test_feedback_count_limit_keeps_newest(session):
    for n in range(MAX_FEEDBACKS + 5):
        add_feedback(session, n, "interested")
    lines = section(build_interest_context(session), "### 「興味あり」").splitlines()
    assert len(lines) == MAX_FEEDBACKS
    assert lines[0] == f"- Article {MAX_FEEDBACKS + 4}（{FEED_NAME}）"
    assert lines[-1] == f"- Article 5（{FEED_NAME}）"


def test_feedback_char_limit_keeps_newest(session):
    long = "x" * (MAX_TITLE_CHARS * 2)
    for n in range(MAX_FEEDBACKS):
        add_feedback(session, n, "interested" if n % 2 else "not_interested", title=f"{n} {long}")
    ctx = build_interest_context(session)
    lines = (
        section(ctx, "### 「興味あり」").splitlines()
        + section(ctx, "### 「興味なし」").splitlines()
    )
    assert sum(len(line) + 1 for line in lines) <= MAX_FEEDBACK_CHARS
    assert len(lines) < MAX_FEEDBACKS
    kept = sorted(int(line[2:].split(" ", 1)[0]) for line in lines)
    # 新しいものから連続して残る
    assert kept == list(range(MAX_FEEDBACKS - len(lines), MAX_FEEDBACKS))
    # タイトルは上限で切り詰める
    assert all(len(line.split("（", 1)[0]) == 2 + MAX_TITLE_CHARS for line in lines)
    assert all(line.split("（", 1)[0].endswith("…") for line in lines)
