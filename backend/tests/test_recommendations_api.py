"""レコメンドAPIと、記事APIの recommendation のテスト。"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from deep_tracker.api import recommendations as api
from deep_tracker.api.deps import get_session
from deep_tracker.config import load_settings
from deep_tracker.config.models import RecommendSettings
from deep_tracker.db import (
    AiJob,
    Article,
    ArticleRecommendation,
    Feed,
    FeedGroup,
    Interest,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.main import app
from deep_tracker.recommend import RESCORE_FLAG, context_hash, current_context_hash

BASE = datetime(2026, 10, 1, tzinfo=UTC)
AWS_URL = "https://aws.amazon.com/jp/about-aws/whats-new/recent/feed/"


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
def recommend_settings(monkeypatch):
    s = load_settings().model_copy(update={"recommend": RecommendSettings(min_score=60)})
    monkeypatch.setattr(api, "get_settings", lambda: s)
    return s


@pytest.fixture
def client(session, recommend_settings):
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def feed(session):
    f = Feed(name="AWS What's New", url=AWS_URL)
    session.add(f)
    session.commit()
    return f


def add_article(session, feed, n, score=None, ctx="x" * 64, **kw) -> Article:
    a = Article(
        feed_id=feed.id,
        guid=f"g{n}",
        title=f"Article {n}",
        url=f"https://example.com/{n}",
        published_at=BASE + timedelta(hours=n),
        **kw,
    )
    session.add(a)
    session.flush()
    if score is not None:
        session.add(
            ArticleRecommendation(article_id=a.id, score=score, reason=f"理由{n}", context_hash=ctx)
        )
    session.commit()
    return a


def add_interest(session, text="Rust"):
    session.add(Interest(text=text))
    session.commit()


def ids(res):
    return [i["id"] for i in res.json()["items"]]


def test_list_sorted_by_score_then_recency_and_min_score(client, session, feed):
    a1 = add_article(session, feed, 1, score=90)
    a2 = add_article(session, feed, 2, score=90)
    a3 = add_article(session, feed, 3, score=70)
    add_article(session, feed, 4, score=30)
    add_article(session, feed, 5)  # 未採点
    res = client.get("/api/recommendations")
    assert res.status_code == 200
    # 既定の min_score は設定値（60）。同点は新しい順
    assert ids(res) == [a2.id, a1.id, a3.id]
    body = res.json()
    assert body["total"] == 3 and body["limit"] == 20 and body["offset"] == 0
    first = body["items"][0]
    assert first["score"] == 90 and first["reason"] == "理由2"
    assert first["feed_name"] == "AWS What's New" and first["stale"] is False
    assert "scored_at" in first

    assert ids(client.get("/api/recommendations", params={"min_score": 80})) == [a2.id, a1.id]
    assert len(ids(client.get("/api/recommendations", params={"min_score": 0}))) == 4
    assert client.get("/api/recommendations", params={"min_score": 101}).status_code == 422


def test_list_pagination(client, session, feed):
    for n in range(1, 6):
        add_article(session, feed, n, score=80)
    res = client.get("/api/recommendations", params={"limit": 2, "offset": 2})
    assert ids(res) == [3, 2]
    assert res.json()["total"] == 5


def test_list_filters(client, session, feed):
    other = Feed(name="other", url="https://example.com/o")
    group = FeedGroup(name="g")
    session.add_all([other, group])
    session.flush()
    other.group_id = group.id
    session.commit()
    a1 = add_article(session, feed, 1, score=80)
    a2 = add_article(session, other, 2, score=80)
    a3 = add_article(session, feed, 3, score=80, is_read=True)

    assert set(ids(client.get("/api/recommendations", params={"feed_id": other.id}))) == {a2.id}
    assert set(ids(client.get("/api/recommendations", params={"group_id": group.id}))) == {a2.id}
    assert set(ids(client.get("/api/recommendations", params={"unread_only": True}))) == {
        a1.id,
        a2.id,
    }
    res = client.get(
        "/api/recommendations",
        params={
            "since": (BASE + timedelta(hours=2)).isoformat(),
            "until": (BASE + timedelta(hours=3)).isoformat(),
        },
    )
    assert ids(res) == [a2.id]
    assert a3.id in ids(client.get("/api/recommendations"))


def test_stale_flag(client, session, feed):
    add_interest(session)
    current = current_context_hash(session)
    fresh = add_article(session, feed, 1, score=80, ctx=current)
    old = add_article(session, feed, 2, score=80, ctx=context_hash("old"))
    by_id = {i["id"]: i for i in client.get("/api/recommendations").json()["items"]}
    assert by_id[fresh.id]["stale"] is False
    assert by_id[old.id]["stale"] is True


def test_status_empty(client):
    res = client.get("/api/recommendations/status")
    assert res.status_code == 200
    assert res.json() == {
        "last_scored_at": None,
        "scored_count": 0,
        "stale_count": 0,
        "rescore_status": "none",
        "has_interest": False,
        "enabled": True,
        "min_score": 60,
        "window_days": 14,
        "rescore_job_id": None,
        "rescore_article_count": None,
        "rescore_error": None,
        "rescore_rate_limited": False,
        "rescore_reset_text": None,
    }


def test_status_counts_and_rescore_state(client, session, feed):
    add_interest(session)
    current = current_context_hash(session)
    add_article(session, feed, 1, score=80, ctx=current)
    add_article(session, feed, 2, score=50, ctx="z" * 64)
    body = client.get("/api/recommendations/status").json()
    assert body["scored_count"] == 2 and body["stale_count"] == 1
    assert body["has_interest"] is True and body["last_scored_at"] is not None

    # 再計算以外のジョブは無関係
    session.add(AiJob(kind="score_articles", status="running", input={"article_ids": [1]}))
    session.commit()
    assert client.get("/api/recommendations/status").json()["rescore_status"] == "none"

    job = AiJob(
        kind="score_articles", status="pending", input={"article_ids": [1], RESCORE_FLAG: True}
    )
    session.add(job)
    session.commit()
    assert client.get("/api/recommendations/status").json()["rescore_status"] == "pending"
    job.status = "running"
    session.commit()
    assert client.get("/api/recommendations/status").json()["rescore_status"] == "running"
    job.status = "failed"
    session.commit()
    assert client.get("/api/recommendations/status").json()["rescore_status"] == "failed"
    job.status = "succeeded"
    session.commit()
    body = client.get("/api/recommendations/status").json()
    assert body["rescore_status"] == "none" and body["rescore_job_id"] == job.id
    assert body["rescore_article_count"] == 1


def test_status_rescore_failure_details(client, session, feed):
    jobs = [
        AiJob(
            kind="score_articles",
            status=status,
            error=error,
            input={"article_ids": [n], RESCORE_FLAG: True},
        )
        for n, (status, error) in enumerate(
            [
                ("failed", "採点に失敗しました"),
                ("failed", "利用制限に達しました: limit（解除予定: 3pm (Asia/Tokyo)）"),
                ("succeeded", None),
            ]
        )
    ]
    session.add_all(jobs)
    session.commit()
    body = client.get("/api/recommendations/status").json()
    assert body["rescore_status"] == "failed"
    assert body["rescore_job_id"] == jobs[-1].id
    assert body["rescore_article_count"] == 3
    # 利用制限の失敗を優先する
    assert body["rescore_rate_limited"] is True
    assert body["rescore_reset_text"] == "3pm (Asia/Tokyo)"
    assert body["rescore_error"].startswith("利用制限に達しました")

    jobs[1].status = "succeeded"
    session.commit()
    body = client.get("/api/recommendations/status").json()
    assert body["rescore_rate_limited"] is False and body["rescore_reset_text"] is None
    assert body["rescore_error"] == "採点に失敗しました"


def test_neighbors_follow_recommendation_order(client, session, feed):
    a1 = add_article(session, feed, 1, score=90)
    a2 = add_article(session, feed, 2, score=70)
    a3 = add_article(session, feed, 3, score=70)  # 同点は新しい順なので a2 より上
    a4 = add_article(session, feed, 4, score=40)  # 下限（60）未満
    a5 = add_article(session, feed, 5)  # 未採点

    def nb(article, **params):
        res = client.get(f"/api/recommendations/{article.id}/neighbors", params=params)
        assert res.status_code == 200
        body = res.json()
        return (
            body["higher"] and body["higher"]["id"],
            body["lower"] and body["lower"]["id"],
        )

    assert nb(a1) == (None, a3.id)
    assert nb(a3) == (a1.id, a2.id)
    assert nb(a2) == (a3.id, None)
    assert nb(a2, min_score=0) == (a3.id, a4.id)
    assert nb(a4, min_score=0) == (a2.id, None)
    assert nb(a5) == (None, None)
    # 絞り込み条件（未読のみ）
    a3.is_read = True
    session.commit()
    assert nb(a1, unread_only=True) == (None, a2.id)
    assert client.get("/api/recommendations/9999/neighbors").status_code == 404


def error_code(res):
    return res.json()["detail"]["code"]


def test_rescore_enqueues_jobs(client, session, feed):
    add_interest(session)
    now = datetime.now(UTC)
    a = Article(feed_id=feed.id, guid="r", title="recent", published_at=now)
    session.add(a)
    session.commit()
    res = client.post("/api/recommendations/rescore")
    assert res.status_code == 202
    job_ids = res.json()["job_ids"]
    assert len(job_ids) == 1
    job = session.get(AiJob, job_ids[0])
    assert job.input == {"article_ids": [a.id], RESCORE_FLAG: True}
    assert client.get("/api/recommendations/status").json()["rescore_status"] == "pending"


def test_rescore_conflict_when_running(client, session, feed):
    add_interest(session)
    session.add(
        AiJob(
            kind="score_articles", status="running", input={"article_ids": [1], RESCORE_FLAG: True}
        )
    )
    session.commit()
    res = client.post("/api/recommendations/rescore")
    assert res.status_code == 409
    assert error_code(res) == "rescore_running"


def test_rescore_disabled(client, session, monkeypatch, recommend_settings):
    add_interest(session)
    disabled = recommend_settings.model_copy(update={"recommend": RecommendSettings(enabled=False)})
    monkeypatch.setattr(api, "get_settings", lambda: disabled)
    res = client.post("/api/recommendations/rescore")
    assert res.status_code == 400
    assert error_code(res) == "recommend_disabled"


def test_rescore_without_interest(client):
    res = client.post("/api/recommendations/rescore")
    assert res.status_code == 400
    assert error_code(res) == "no_interest"


def test_articles_include_recommendation(client, session, feed):
    add_interest(session)
    current = current_context_hash(session)
    scored = add_article(session, feed, 1, score=75, ctx=current)
    stale = add_article(session, feed, 2, score=40, ctx="q" * 64)
    plain = add_article(session, feed, 3)

    items = {i["id"]: i for i in client.get("/api/articles").json()["items"]}
    assert items[scored.id]["recommendation"] == {"score": 75, "reason": "理由1", "stale": False}
    assert items[stale.id]["recommendation"]["stale"] is True
    assert items[plain.id]["recommendation"] is None

    detail = client.get(f"/api/articles/{scored.id}").json()
    assert detail["recommendation"] == {"score": 75, "reason": "理由1", "stale": False}
    assert client.get(f"/api/articles/{plain.id}").json()["recommendation"] is None
    # 既存フィールドは変わらない
    assert detail["title"] == "Article 1" and "feedback" in detail and "newer" in detail


def unread_count(client) -> int:
    res = client.get("/api/recommendations/unread-count")
    assert res.status_code == 200
    return res.json()["total"]


def add_recent(session, feed, n, score, days_ago=1, **kw) -> Article:
    a = add_article(session, feed, n, score=score, **kw)
    a.published_at = datetime.now(UTC) - timedelta(days=days_ago)
    session.commit()
    return a


def test_unread_count_excludes_low_score_read_and_old(client, session, feed):
    add_interest(session)
    add_recent(session, feed, 1, score=60)
    # 古いスコア（stale）も一覧に出るので数える
    add_recent(session, feed, 2, score=90, ctx="old" * 10)
    add_recent(session, feed, 3, score=59)
    add_recent(session, feed, 4, score=90, is_read=True)
    add_recent(session, feed, 5, score=90, days_ago=15)
    add_recent(session, feed, 6, score=None)

    assert unread_count(client) == 2


def test_unread_count_uses_fetched_at_without_published_at(client, session, feed):
    add_interest(session)
    a = add_article(session, feed, 1, score=80)
    a.published_at = None
    a.fetched_at = datetime.now(UTC) - timedelta(days=1)
    session.commit()

    assert unread_count(client) == 1


def test_unread_count_follows_read_state(client, session, feed):
    add_interest(session)
    a = add_recent(session, feed, 1, score=80)
    assert unread_count(client) == 1

    a.is_read = True
    session.commit()
    assert unread_count(client) == 0


def test_unread_count_is_zero_without_interest(client, session, feed):
    add_recent(session, feed, 1, score=80)

    assert unread_count(client) == 0


def test_unread_count_is_zero_when_disabled(client, session, feed, recommend_settings, monkeypatch):
    add_interest(session)
    add_recent(session, feed, 1, score=80)
    disabled = recommend_settings.model_copy(update={"recommend": RecommendSettings(enabled=False)})
    monkeypatch.setattr(api, "get_settings", lambda: disabled)

    assert unread_count(client) == 0
