from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from deep_tracker.api.deps import get_session
from deep_tracker.api.interests import MAX_COUNT, MAX_LENGTH
from deep_tracker.config import load_settings
from deep_tracker.db import Interest, create_db_engine, make_session_factory, upgrade_db
from deep_tracker.main import app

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


@pytest.fixture
def client(session):
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app)
    app.dependency_overrides.clear()


def add(client, text):
    return client.post("/api/interests", json={"text": text})


def test_create_and_list_in_creation_order(client):
    r = add(client, "  Kubernetes の運用自動化\nノードの自動修復  ")
    assert r.status_code == 201
    body = r.json()
    assert body["text"] == "Kubernetes の運用自動化\nノードの自動修復"  # 前後空白のみ除去
    assert body["created_at"] == body["updated_at"]
    add(client, "AWSのサーバーレス")
    add(client, "生成AI")
    texts = [i["text"] for i in client.get("/api/interests").json()]
    assert texts == ["Kubernetes の運用自動化\nノードの自動修復", "AWSのサーバーレス", "生成AI"]


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_empty_is_rejected(client, text):
    r = add(client, text)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "invalid_text"


def test_length_limit(client):
    assert add(client, "あ" * MAX_LENGTH).status_code == 201
    # 前後の空白は文字数に含めない
    assert add(client, " " + "い" * MAX_LENGTH + "\n").status_code == 201
    r = add(client, "う" * (MAX_LENGTH + 1))
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "text_too_long"
    assert f"現在 {MAX_LENGTH + 1}文字" in r.json()["detail"]["message"]


@pytest.mark.parametrize("dup", ["aws lambda", "  AWS   Lambda ", "AWS\nLambda"])
def test_duplicate_is_rejected(client, dup):
    """前後・連続する空白（改行を含む）と大文字・小文字の違いは同じ内容とみなす。"""
    assert add(client, "AWS Lambda").status_code == 201
    r = add(client, dup)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "duplicate_interest"


def test_fullwidth_case_is_ignored(client):
    assert add(client, "ＡＷＳ").status_code == 201
    assert add(client, "ａｗｓ").status_code == 409


def test_count_limit(client, session):
    for i in range(MAX_COUNT):
        session.add(Interest(text=f"topic {i}"))
    session.commit()
    r = add(client, "one more")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "interest_limit"
    # 上限に達していても編集はできる
    first = client.get("/api/interests").json()[0]
    assert client.patch(f"/api/interests/{first['id']}", json={"text": "edited"}).status_code == 200


def test_update(client):
    a = add(client, "AWS").json()
    b = add(client, "GCP").json()
    r = client.patch(f"/api/interests/{a['id']}", json={"text": " Azure "})
    assert r.status_code == 200
    assert r.json()["text"] == "Azure"
    assert r.json()["created_at"] == a["created_at"]
    assert r.json()["updated_at"] >= a["updated_at"]
    # 自分自身との重複は許す（大文字・小文字の変更など）
    assert client.patch(f"/api/interests/{a['id']}", json={"text": "azure"}).status_code == 200
    # 他の興味情報との重複は不可
    r = client.patch(f"/api/interests/{a['id']}", json={"text": "gcp"})
    assert r.status_code == 409
    assert client.patch(f"/api/interests/{b['id']}", json={"text": ""}).status_code == 422
    assert client.patch("/api/interests/999", json={"text": "x"}).status_code == 404


def test_update_same_text_keeps_updated_at(client):
    a = add(client, "AWS").json()
    r = client.patch(f"/api/interests/{a['id']}", json={"text": "AWS "})
    assert r.json()["updated_at"] == a["updated_at"]


def test_delete(client):
    a = add(client, "AWS").json()
    assert client.delete(f"/api/interests/{a['id']}").status_code == 204
    assert client.get("/api/interests").json() == []
    r = client.delete(f"/api/interests/{a['id']}")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "interest_not_found"


def test_migration_upgrade_and_downgrade(tmp_path):
    """0005 の既存データが 0006 の適用・取り消しで変わらないこと。"""
    db = tmp_path / "m.db"
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    cfg.attributes["db_path"] = str(db)
    command.upgrade(cfg, "0005")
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
        command.upgrade(cfg, "0006")
        names = set(inspect(engine).get_table_names())
        assert {"interests", "article_feedbacks"} <= names
        fks = inspect(engine).get_foreign_keys("article_feedbacks")
        assert fks[0]["referred_table"] == "articles"
        assert fks[0]["options"].get("ondelete") == "SET NULL"
        with engine.connect() as conn:
            assert conn.execute(text("SELECT title FROM articles")).scalar() == "t"
        command.downgrade(cfg, "0005")
        names = set(inspect(engine).get_table_names())
        assert not {"interests", "article_feedbacks"} & names
        with engine.connect() as conn:
            assert conn.execute(text("SELECT title FROM articles")).scalar() == "t"
    finally:
        engine.dispose()
