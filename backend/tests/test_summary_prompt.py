from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from deep_tracker.ai import AIProvider, AIResult
from deep_tracker.api.deps import get_session
from deep_tracker.api.summary_prompt import ERROR_EMPTY, ERROR_TOO_LONG, ERROR_UNCHANGED
from deep_tracker.config import load_settings
from deep_tracker.db import (
    Article,
    Feed,
    SummaryPromptVersion,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.main import app
from deep_tracker.summary import generate_summary, prompt

BACKEND_ROOT = Path(__file__).resolve().parents[1]
END = datetime(2026, 1, 8, tzinfo=UTC)
START = END - timedelta(days=7)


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


def test_initial_state_is_default(client):
    r = client.get("/api/summary-prompt")
    assert r.status_code == 200
    body = r.json()
    assert body["is_default"] is True
    assert body["version_id"] is None
    assert body["body"] == body["default_body"] == prompt.default_body()
    assert "article_ids" in body["output_format"]
    assert "article_ids" not in body["body"]  # 出力形式は編集対象から切り離している
    assert client.get("/api/summary-prompt/versions").json() == []


def test_put_adds_version_and_lists_newest_first(client):
    r = client.put("/api/summary-prompt", json={"body": "  新しいプロンプト  "})
    assert r.status_code == 200
    assert r.json()["body"] == "新しいプロンプト"
    assert r.json()["is_default"] is False
    client.put("/api/summary-prompt", json={"body": "二版目"})
    versions = client.get("/api/summary-prompt/versions").json()
    assert [v["body"] for v in versions] == ["二版目", "新しいプロンプト"]
    assert client.get("/api/summary-prompt").json()["body"] == "二版目"


def test_reset_to_default_adds_version_and_keeps_history(client):
    client.put("/api/summary-prompt", json={"body": "独自"})
    default = client.get("/api/summary-prompt").json()["default_body"]
    assert client.put("/api/summary-prompt", json={"body": default}).status_code == 200
    versions = client.get("/api/summary-prompt/versions").json()
    assert [v["body"] for v in versions] == [default, "独自"]


def test_validation_errors(client):
    r = client.put("/api/summary-prompt", json={"body": "  \n "})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, ERROR_EMPTY)
    r = client.put("/api/summary-prompt", json={"body": "あ" * (prompt.MAX_BODY_LENGTH + 1)})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, ERROR_TOO_LONG)
    assert (
        client.put("/api/summary-prompt", json={"body": "あ" * prompt.MAX_BODY_LENGTH}).status_code
        == 200
    )
    # 現行版と同一（前後の空白を除く）は追加しない。履歴0件のときはデフォルトとの同一も対象
    r = client.put("/api/summary-prompt", json={"body": "あ" * prompt.MAX_BODY_LENGTH + "\n"})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, ERROR_UNCHANGED)
    assert len(client.get("/api/summary-prompt/versions").json()) == 1


def test_unchanged_from_default_rejected(client):
    default = client.get("/api/summary-prompt").json()["default_body"]
    r = client.put("/api/summary-prompt", json={"body": default})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, ERROR_UNCHANGED)


def test_old_versions_pruned(session, monkeypatch):
    monkeypatch.setattr(prompt, "MAX_VERSIONS", 3)
    for i in range(5):
        prompt.add_version(session, f"v{i}")
    bodies = [v.body for v in session.scalars(select(SummaryPromptVersion).order_by("id"))]
    assert bodies == ["v2", "v3", "v4"]


def test_build_prompt_default_and_group(session):
    p = prompt.build_prompt(session)
    assert p.startswith(prompt.default_body())
    assert p.endswith(prompt.output_format())
    grouped = prompt.build_prompt(session, "AWS")
    assert grouped.startswith(p)
    assert "「AWS」カテゴリ" in grouped


def test_build_prompt_uses_latest_version_with_fixed_parts(session):
    prompt.add_version(session, "古い")
    prompt.add_version(session, "最新の基本部分")
    p = prompt.build_prompt(session, "AWS")
    assert p.startswith("最新の基本部分\n\n")
    assert "古い" not in p
    assert prompt.output_format() in p  # 出力形式は編集しても必ず付く
    assert "「AWS」カテゴリ" in p


class MockProvider(AIProvider):
    def __init__(self):
        self.prompts = []

    def generate(self, prompt, *, system_prompt=None, input_text=None):
        self.prompts.append(prompt)
        return AIResult(
            text='{"overview": "o", "topics": [{"title": "t", "summary": "s", "article_ids": [1]}]}'
        )


def test_generate_summary_uses_edited_prompt(session):
    feed = Feed(name="f", url="https://example.com/feed")
    session.add(feed)
    session.flush()
    session.add(
        Article(
            feed=feed,
            guid="a",
            url="https://example.com/a",
            title="a",
            content="x",
            published_at=START + timedelta(days=1),
        )
    )
    session.commit()
    prompt.add_version(session, "編集済みの基本部分")
    provider = MockProvider()
    generate_summary(session, provider, START, END)
    assert provider.prompts[0].startswith("編集済みの基本部分\n\n")
    assert prompt.output_format() in provider.prompts[0]


def test_migration_creates_and_drops_table(tmp_path):
    db = tmp_path / "m.db"
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    cfg.attributes["db_path"] = str(db)
    command.upgrade(cfg, "0009")
    engine = create_db_engine(db)
    assert "summary_prompt_versions" in inspect(engine).get_table_names()
    engine.dispose()
    command.downgrade(cfg, "0008")
    engine = create_db_engine(db)
    assert "summary_prompt_versions" not in inspect(engine).get_table_names()
    engine.dispose()
