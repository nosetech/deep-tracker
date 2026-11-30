from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from deep_tracker.api.deps import get_session
from deep_tracker.config import load_settings
from deep_tracker.db import (
    Article,
    ArticleFeedback,
    Feed,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.main import app

BASE = datetime(2026, 10, 1, tzinfo=UTC)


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
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def feed(session):
    f = Feed(
        name="AWS What's New", url="https://aws.amazon.com/jp/about-aws/whats-new/recent/feed/"
    )
    session.add(f)
    session.commit()
    return f


def add_article(session, feed, n, **kw) -> Article:
    a = Article(
        feed_id=feed.id,
        guid=f"g{n}",
        title=f"Article {n}",
        url=f"https://example.com/{n}",
        published_at=BASE + timedelta(hours=n),
        **kw,
    )
    session.add(a)
    session.commit()
    return a


def put(client, article_id, value):
    return client.put(f"/api/articles/{article_id}/feedback", json={"value": value})


def count(session) -> int:
    return session.scalar(select(func.count()).select_from(ArticleFeedback))


def test_set_update_and_cancel(client, session, feed):
    a = add_article(session, feed, 1)
    r = put(client, a.id, "interested")
    assert r.status_code == 200
    fb = r.json()["feedback"]
    assert r.json()["id"] == a.id
    assert fb["value"] == "interested"
    # 同じ判定の再指定は何もしない
    again = put(client, a.id, "interested").json()["feedback"]
    assert again == fb
    # 反対の判定で更新（行は1つのまま）
    r = put(client, a.id, "not_interested")
    assert r.json()["feedback"]["value"] == "not_interested"
    assert r.json()["feedback"]["id"] == fb["id"]
    assert r.json()["feedback"]["created_at"] == fb["created_at"]
    assert r.json()["feedback"]["updated_at"] >= fb["updated_at"]
    assert count(session) == 1
    # null で取り消し
    r = put(client, a.id, None)
    assert r.json() == {"id": a.id, "feedback": None}
    assert count(session) == 0
    # 未設定の取り消しもエラーにしない
    assert put(client, a.id, None).status_code == 200


def test_feedback_does_not_change_read_or_mark(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "interested")
    session.refresh(a)
    assert a.is_read is False
    assert a.is_marked is False


def test_invalid_value_and_missing_article(client, session, feed):
    a = add_article(session, feed, 1)
    assert put(client, a.id, "like").status_code == 422
    assert client.put(f"/api/articles/{a.id}/feedback", json={}).status_code == 422
    assert put(client, 999, "interested").status_code == 404
    assert put(client, 999, None).status_code == 404


def test_snapshot(client, session, feed):
    a = add_article(session, feed, 1, title_ja="記事 1")
    put(client, a.id, "interested")
    fb = session.scalar(select(ArticleFeedback))
    assert (fb.article_title, fb.article_title_ja, fb.article_url, fb.feed_name) == (
        "Article 1",
        "記事 1",
        "https://example.com/1",
        "AWS What's New",
    )


def test_article_detail_returns_feedback(client, session, feed):
    a = add_article(session, feed, 1)
    assert client.get(f"/api/articles/{a.id}").json()["feedback"] is None
    put(client, a.id, "not_interested")
    fb = client.get(f"/api/articles/{a.id}").json()["feedback"]
    assert fb["value"] == "not_interested"
    assert set(fb) == {"id", "value", "created_at", "updated_at"}


def test_list_order_filter_and_paging(client, session, feed):
    arts = [add_article(session, feed, n) for n in range(5)]
    values = ["interested", "not_interested", "interested", "interested", "not_interested"]
    for a, v in zip(arts, values, strict=True):
        put(client, a.id, v)
    # 判定を変えると判定日時が新しくなり、先頭に来る
    put(client, arts[0].id, "not_interested")

    r = client.get("/api/feedbacks").json()
    assert [i["article_id"] for i in r["items"]] == [
        arts[0].id,
        arts[4].id,
        arts[3].id,
        arts[2].id,
        arts[1].id,
    ]
    assert r["total"] == 5
    assert r["per_page"] == 10
    assert r["counts"] == {"all": 5, "interested": 2, "not_interested": 3}

    r = client.get("/api/feedbacks", params={"value": "interested"}).json()
    assert [i["article_id"] for i in r["items"]] == [arts[3].id, arts[2].id]
    assert r["total"] == 2
    assert r["counts"]["all"] == 5

    r = client.get("/api/feedbacks", params={"per_page": 2, "page": 3}).json()
    assert [i["article_id"] for i in r["items"]] == [arts[1].id]
    assert r["total"] == 5

    assert client.get("/api/feedbacks", params={"value": "x"}).status_code == 422
    assert client.get("/api/feedbacks", params={"per_page": 101}).status_code == 422


def test_list_empty(client):
    r = client.get("/api/feedbacks").json()
    assert r["items"] == []
    assert r["total"] == 0
    assert r["counts"] == {"all": 0, "interested": 0, "not_interested": 0}


def test_list_uses_latest_translation(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "interested")
    a.title_ja = "記事 1"
    session.commit()
    assert client.get("/api/feedbacks").json()["items"][0]["article_title_ja"] == "記事 1"


def test_history_survives_article_deletion(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "interested")
    session.execute(delete(Article).where(Article.id == a.id))
    session.commit()
    session.expire_all()
    item = client.get("/api/feedbacks").json()["items"][0]
    assert item["article_id"] is None
    assert item["article_title"] == "Article 1"
    assert item["article_url"] == "https://example.com/1"
    assert item["feed_name"] == "AWS What's New"


def test_history_survives_feed_deletion(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "interested")
    assert client.delete(f"/api/feeds/{feed.id}").status_code == 204
    session.expire_all()
    assert count(session) == 1
    assert client.get("/api/feedbacks").json()["items"][0]["article_id"] is None


def test_delete_and_restore(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "interested")
    fid = client.get("/api/feedbacks").json()["items"][0]["id"]
    r = client.delete(f"/api/feedbacks/{fid}")
    assert r.status_code == 200
    deleted = r.json()
    assert count(session) == 0
    assert client.get(f"/api/articles/{a.id}").json()["feedback"] is None
    assert client.delete(f"/api/feedbacks/{fid}").status_code == 404

    # 「元に戻す」: 削除した履歴をそのまま渡す
    r = client.post("/api/feedbacks", json=deleted)
    assert r.status_code == 201
    restored = r.json()
    assert {k: v for k, v in restored.items() if k != "id"} == {
        k: v for k, v in deleted.items() if k != "id"
    }
    assert client.get(f"/api/articles/{a.id}").json()["feedback"]["value"] == "interested"
    # その記事に別のフィードバックがすでにある場合は 409
    assert client.post("/api/feedbacks", json=deleted).status_code == 409


def test_delete_returns_latest_translation(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "interested")
    a.title_ja = "記事 1"
    session.commit()
    fid = client.get("/api/feedbacks").json()["items"][0]["id"]
    assert client.delete(f"/api/feedbacks/{fid}").json()["article_title_ja"] == "記事 1"


def test_invalid_value_is_rejected_by_db(session):
    session.add(ArticleFeedback(value="like", article_title="t", feed_name="f"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_restore_for_deleted_article(client, session, feed):
    a = add_article(session, feed, 1)
    put(client, a.id, "not_interested")
    fid = client.get("/api/feedbacks").json()["items"][0]["id"]
    deleted = client.delete(f"/api/feedbacks/{fid}").json()
    session.execute(delete(Article).where(Article.id == a.id))
    session.commit()
    r = client.post("/api/feedbacks", json=deleted)
    assert r.status_code == 201
    assert r.json()["article_id"] is None
    assert r.json()["article_title"] == "Article 1"


def test_restore_requires_timezone(client):
    body = {
        "article_id": None,
        "value": "interested",
        "created_at": "2026-10-01T00:00:00",
        "updated_at": "2026-10-01T00:00:00",
        "article_title": "t",
        "feed_name": "f",
    }
    assert client.post("/api/feedbacks", json=body).status_code == 422
