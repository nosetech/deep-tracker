import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from deep_tracker.api.deps import get_session
from deep_tracker.config import load_settings
from deep_tracker.db import (
    Feed,
    FeedGroup,
    Summary,
    SummaryGroup,
    SummaryGroupMember,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.main import app
from deep_tracker.summary.groups import resolve_summary_group_feeds


@pytest.fixture
def factory(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"db: {{path: {tmp_path / 'test.db'}}}\n", encoding="utf-8")
    settings = load_settings(cfg)
    monkeypatch.setattr("deep_tracker.api.summaries.get_settings", lambda: settings)
    upgrade_db(settings)
    engine = create_db_engine(settings.db.path)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def client(factory):
    def _session():
        with factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def seeded(factory):
    """フィードグループ G（フィード a, b）と、未分類のフィード c, d。"""
    with factory() as s:
        g = FeedGroup(name="G")
        s.add(g)
        s.flush()
        feeds = [
            Feed(name="a", url="https://e.com/a", group_id=g.id),
            Feed(name="b", url="https://e.com/b", group_id=g.id),
            Feed(name="c", url="https://e.com/c"),
            Feed(name="d", url="https://e.com/d"),
        ]
        s.add_all(feeds)
        s.commit()
        return {"group": g.id, **{f.name: f.id for f in feeds}}


def _create(client, name):
    res = client.post("/api/summary-groups", json={"name": name})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_create_rename_delete(client):
    gid = _create(client, "AI")
    assert client.get("/api/summary-groups").json()[0]["name"] == "AI"
    assert client.patch(f"/api/summary-groups/{gid}", json={"name": " ML "}).json()["name"] == "ML"
    assert client.delete(f"/api/summary-groups/{gid}").status_code == 204
    assert client.get("/api/summary-groups").json() == []
    assert client.delete(f"/api/summary-groups/{gid}").status_code == 404


def test_name_validation(client):
    gid = _create(client, "AI")
    other = _create(client, "Cloud")
    empty = client.post("/api/summary-groups", json={"name": "  "})
    assert empty.status_code == 422
    assert empty.json()["detail"]["code"] == "invalid_name"
    dup = client.post("/api/summary-groups", json={"name": "ai"})
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "duplicate_name"
    assert client.patch(f"/api/summary-groups/{other}", json={"name": "AI"}).status_code == 409
    # 自分自身と同じ名前（大文字小文字違い）への変更は認める
    assert client.patch(f"/api/summary-groups/{gid}", json={"name": "ai"}).status_code == 200


def test_members_replace_and_feed_count(client, seeded):
    gid = _create(client, "AI")
    res = client.put(
        f"/api/summary-groups/{gid}/members",
        json={"feed_group_ids": [seeded["group"]], "feed_ids": [seeded["a"], seeded["c"]]},
    )
    assert res.status_code == 200
    # a はフィードグループ経由と直接登録の両方だが、1回だけ数える（a, b, c）
    assert res.json()["feed_count"] == 3
    res = client.put(
        f"/api/summary-groups/{gid}/members", json={"feed_group_ids": [], "feed_ids": [seeded["c"]]}
    )
    assert res.json()["feed_group_ids"] == []
    assert res.json()["feed_count"] == 1


def test_members_unknown_target(client, seeded):
    gid = _create(client, "AI")
    res = client.put(
        f"/api/summary-groups/{gid}/members", json={"feed_group_ids": [999], "feed_ids": []}
    )
    assert res.status_code == 422
    assert client.put("/api/summary-groups/999/members", json={}).status_code == 404


def test_direct_feed_conflict(client, seeded):
    a, b = _create(client, "A"), _create(client, "B")
    client.put(f"/api/summary-groups/{a}/members", json={"feed_ids": [seeded["c"]]})
    res = client.put(f"/api/summary-groups/{b}/members", json={"feed_ids": [seeded["c"]]})
    assert res.status_code == 409
    detail = res.json()["detail"]
    assert detail["code"] == "feed_conflict"
    assert detail["conflicts"] == [
        {"feed_id": seeded["c"], "feed_name": "c", "summary_group_id": a, "summary_group_name": "A"}
    ]
    assert "「c」（A）" in detail["message"]


def test_feed_group_conflicts_with_direct_feed(client, seeded):
    a, b = _create(client, "A"), _create(client, "B")
    client.put(f"/api/summary-groups/{a}/members", json={"feed_ids": [seeded["a"]]})
    res = client.put(f"/api/summary-groups/{b}/members", json={"feed_group_ids": [seeded["group"]]})
    assert res.status_code == 409
    assert res.json()["detail"]["conflicts"][0]["feed_name"] == "a"


def test_direct_feed_conflicts_with_feed_group(client, seeded):
    a, b = _create(client, "A"), _create(client, "B")
    client.put(f"/api/summary-groups/{a}/members", json={"feed_group_ids": [seeded["group"]]})
    res = client.put(f"/api/summary-groups/{b}/members", json={"feed_ids": [seeded["b"]]})
    assert res.status_code == 409
    assert res.json()["detail"]["conflicts"][0]["summary_group_name"] == "A"


def test_same_feed_group_in_two_summary_groups_conflicts(client, seeded):
    a, b = _create(client, "A"), _create(client, "B")
    client.put(f"/api/summary-groups/{a}/members", json={"feed_group_ids": [seeded["group"]]})
    res = client.put(f"/api/summary-groups/{b}/members", json={"feed_group_ids": [seeded["group"]]})
    assert res.status_code == 409


def test_feed_group_change_conflict(client, seeded):
    """直接登録先と、移動先フィードグループの登録先が食い違うフィードグループ変更は 409。"""
    a, b = _create(client, "A"), _create(client, "B")
    client.put(f"/api/summary-groups/{a}/members", json={"feed_ids": [seeded["c"]]})
    client.put(f"/api/summary-groups/{b}/members", json={"feed_group_ids": [seeded["group"]]})
    res = client.patch(f"/api/feeds/{seeded['c']}", json={"group_id": seeded["group"]})
    assert res.status_code == 409
    detail = res.json()["detail"]
    assert detail["code"] == "feed_conflict"
    assert detail["conflicts"][0]["summary_group_name"] == "A"
    # 同じサマリ用グループ内、または登録のない移動は認める
    client.put(f"/api/summary-groups/{a}/members", json={"feed_ids": [seeded["c"]]})
    client.put(f"/api/summary-groups/{b}/members", json={"feed_group_ids": []})
    assert (
        client.patch(f"/api/feeds/{seeded['c']}", json={"group_id": seeded["group"]}).status_code
        == 200
    )


def test_resolve_feeds(factory, seeded):
    with factory() as s:
        sg = SummaryGroup(name="A")
        s.add(sg)
        s.flush()
        s.add_all(
            [
                SummaryGroupMember(summary_group_id=sg.id, feed_group_id=seeded["group"]),
                SummaryGroupMember(summary_group_id=sg.id, feed_id=seeded["c"]),
            ]
        )
        s.commit()
        assert resolve_summary_group_feeds(s, sg.id) == {seeded["a"], seeded["b"], seeded["c"]}
        assert resolve_summary_group_feeds(s, None) == {seeded["d"]}


def test_deleting_feed_or_feed_group_removes_membership(client, factory, seeded):
    gid = _create(client, "A")
    client.put(
        f"/api/summary-groups/{gid}/members",
        json={"feed_group_ids": [seeded["group"]], "feed_ids": [seeded["c"]]},
    )
    assert client.delete(f"/api/feeds/{seeded['c']}").status_code == 204
    assert client.delete(f"/api/feed-groups/{seeded['group']}").status_code == 204
    out = client.get("/api/summary-groups").json()[0]
    assert out["feed_ids"] == []
    assert out["feed_group_ids"] == []
    with factory() as s:
        assert s.scalars(select(SummaryGroupMember)).all() == []


def test_delete_removes_group_summaries_only(client, factory, seeded):
    gid = _create(client, "A")
    now = datetime.now(UTC)
    with factory() as s:
        for group_id in (gid, None):
            s.add(
                Summary(
                    period_start=now - timedelta(days=7),
                    period_end=now,
                    body=json.dumps({"overview": "o", "topics": []}),
                    status="succeeded",
                    summary_group_id=group_id,
                )
            )
        s.commit()
    assert client.delete(f"/api/summary-groups/{gid}").status_code == 204
    with factory() as s:
        assert [x.summary_group_id for x in s.scalars(select(Summary))] == [None]


def test_existing_summaries_are_others_after_migration(factory):
    with factory() as s:
        s.add(
            Summary(
                period_start=datetime.now(UTC) - timedelta(days=7),
                period_end=datetime.now(UTC),
                status="succeeded",
            )
        )
        s.commit()
        assert s.scalar(select(Summary.summary_group_id)) is None
