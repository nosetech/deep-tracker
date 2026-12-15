from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text

from deep_tracker.config import load_settings
from deep_tracker.db import (
    Article,
    Feed,
    Investigation,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.db.models import utcnow
from deep_tracker.investigation import (
    INTERRUPTED_ERROR,
    STATUS_CANCELLED,
    STATUS_CREATED,
    STATUS_CREATING,
    STATUS_DRAFTED,
    STATUS_DRAFTING,
    STATUS_FAILED,
    recover_interrupted_investigations,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]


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


def make_article(session, guid="g1"):
    feed = Feed(url=f"https://example.com/{guid}.xml", name="f")
    session.add(feed)
    session.flush()
    article = Article(feed_id=feed.id, guid=guid, title="t", url="https://example.com/a")
    session.add(article)
    session.commit()
    return article


def add(session, article, status=STATUS_DRAFTING, **kw):
    inv = Investigation(article_id=article.id, instruction="調べて", status=status, **kw)
    session.add(inv)
    session.commit()
    return inv


def test_defaults(session):
    inv = Investigation(article_id=make_article(session).id, instruction="x")
    session.add(inv)
    session.commit()
    assert inv.status == STATUS_DRAFTING
    assert inv.draft_title is None and inv.issue_number is None and inv.error is None
    assert inv.created_at and inv.updated_at


def test_multiple_per_article_and_cascade_on_article_delete(session):
    article = make_article(session)
    other = make_article(session, "g2")
    add(
        session,
        article,
        STATUS_CREATED,
        issue_number=1,
        issue_url="https://github.com/a/b/issues/1",
    )
    add(session, article)
    keep = add(session, other)
    session.delete(article)
    session.commit()
    assert [i.id for i in session.scalars(select(Investigation))] == [keep.id]


def test_cascade_when_feed_deleted_with_sql(session):
    article = make_article(session)
    add(session, article)
    session.execute(text("DELETE FROM articles"))
    session.commit()
    assert session.scalars(select(Investigation)).all() == []


def test_recover_interrupted(session):
    article = make_article(session)
    drafting = add(session, article, STATUS_DRAFTING)
    creating = add(session, article, STATUS_CREATING)
    others = [add(session, article, s) for s in (STATUS_DRAFTED, STATUS_CREATED, STATUS_CANCELLED)]
    failed = add(session, article, STATUS_FAILED, error="元の理由")
    assert recover_interrupted_investigations(session) == 2
    session.expire_all()
    assert (drafting.status, drafting.error) == (STATUS_FAILED, INTERRUPTED_ERROR)
    assert creating.status == STATUS_FAILED
    assert "GitHub 上で確認" in creating.error
    assert [i.status for i in others] == [STATUS_DRAFTED, STATUS_CREATED, STATUS_CANCELLED]
    assert failed.error == "元の理由"
    assert recover_interrupted_investigations(session) == 0


def test_recover_updates_updated_at(session):
    inv = add(session, make_article(session))
    inv.updated_at = utcnow() - timedelta(days=1)
    session.commit()
    before = inv.updated_at
    recover_interrupted_investigations(session)
    session.refresh(inv)
    assert inv.updated_at > before


def test_index_exists(session):
    idx = {i["name"]: i for i in inspect(session.get_bind()).get_indexes("investigations")}
    assert idx["ix_investigations_article_id_created_at"]["column_names"] == [
        "article_id",
        "created_at",
    ]


def test_migration_upgrade_from_existing_db_and_downgrade(tmp_path):
    db = tmp_path / "m.db"
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    cfg.attributes["db_path"] = str(db)
    command.upgrade(cfg, "0009")
    engine = create_db_engine(db)
    assert "investigations" not in inspect(engine).get_table_names()
    engine.dispose()
    command.upgrade(cfg, "head")
    engine = create_db_engine(db)
    assert "investigations" in inspect(engine).get_table_names()
    engine.dispose()
    command.downgrade(cfg, "0009")
    engine = create_db_engine(db)
    assert "investigations" not in inspect(engine).get_table_names()
    engine.dispose()
