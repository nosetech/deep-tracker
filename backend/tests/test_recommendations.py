"""おすすめスコア（article_recommendations）のDBのテスト。"""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from deep_tracker.config import load_settings
from deep_tracker.db import (
    Article,
    ArticleRecommendation,
    Feed,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
HASH = "a" * 64


@pytest.fixture
def session(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"db: {{path: {tmp_path / 'test.db'}}}\n", encoding="utf-8")
    s = load_settings(cfg)
    upgrade_db(s)
    engine = create_db_engine(s.db.path)
    with make_session_factory(engine)() as sess:
        yield sess
    engine.dispose()


@pytest.fixture
def article(session):
    f = Feed(name="f", url="https://example.com/feed")
    session.add(f)
    session.commit()
    a = Article(feed_id=f.id, guid="g", title="t")
    session.add(a)
    session.commit()
    return a


def test_save_and_read(session, article):
    session.add(
        ArticleRecommendation(article_id=article.id, score=85, reason="理由", context_hash=HASH)
    )
    session.commit()
    session.expire_all()
    r = session.scalar(select(ArticleRecommendation))
    assert (r.article_id, r.score, r.reason, r.context_hash) == (article.id, 85, "理由", HASH)
    assert r.scored_at.tzinfo is not None


def test_one_row_per_article(session, article):
    for _ in range(2):
        session.add(
            ArticleRecommendation(article_id=article.id, score=50, reason="r", context_hash=HASH)
        )
    with pytest.raises(IntegrityError):
        session.commit()


@pytest.mark.parametrize("score", [-1, 101])
def test_score_range(session, article, score):
    session.add(
        ArticleRecommendation(article_id=article.id, score=score, reason="r", context_hash=HASH)
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_deleted_with_article(session, article):
    session.add(
        ArticleRecommendation(article_id=article.id, score=70, reason="r", context_hash=HASH)
    )
    session.commit()
    session.delete(article)
    session.commit()
    assert session.scalar(select(ArticleRecommendation)) is None


def test_migration_upgrade_and_downgrade(tmp_path):
    """0006 の既存データが 0007 の適用・取り消しで変わらないこと。"""
    db = tmp_path / "m.db"
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    cfg.attributes["db_path"] = str(db)
    command.upgrade(cfg, "0006")
    engine = create_db_engine(db)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO feeds (id, name, url, enabled, created_at)"
                    " VALUES (1, 'f', 'https://example.com/feed', 1, '2026-10-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO articles (id, feed_id, guid, title, fetched_at,"
                    " is_read, is_marked, translation_truncated)"
                    " VALUES (1, 1, 'g', 't', '2026-10-01 00:00:00', 0, 0, 0)"
                )
            )
        command.upgrade(cfg, "0007")
        insp = inspect(engine)
        assert "article_recommendations" in insp.get_table_names()
        fks = insp.get_foreign_keys("article_recommendations")
        assert fks[0]["referred_table"] == "articles"
        assert fks[0]["options"].get("ondelete") == "CASCADE"
        indexes = {i["name"] for i in insp.get_indexes("article_recommendations")}
        assert {
            "ix_article_recommendations_score",
            "ix_article_recommendations_scored_at",
        } <= indexes
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO article_recommendations"
                    " (article_id, score, reason, scored_at, context_hash)"
                    " VALUES (1, 90, 'r', '2026-10-02 00:00:00', :h)"
                ),
                {"h": HASH},
            )
            assert conn.execute(text("SELECT title FROM articles")).scalar() == "t"
        command.downgrade(cfg, "0006")
        assert "article_recommendations" not in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT title FROM articles")).scalar() == "t"
        # 取り消し後に再適用できる
        command.upgrade(cfg, "0007")
        assert "article_recommendations" in inspect(engine).get_table_names()
    finally:
        engine.dispose()
