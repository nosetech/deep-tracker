"""AIによるおすすめスコアの採点（#154）のテスト。AIProvider はフェイク。"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from deep_tracker.ai import AIError, AIProvider, AIResult, RateLimitError
from deep_tracker.config import load_settings
from deep_tracker.config.models import RecommendSettings
from deep_tracker.db import (
    AiJob,
    Article,
    ArticleRecommendation,
    Feed,
    Interest,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.interest import build_interest_context
from deep_tracker.jobs.ai_jobs import (
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    AIJobRunner,
    enqueue_job,
    is_rate_limited,
)
from deep_tracker.recommend import (
    JOB_KIND,
    MAX_EXCERPT_CHARS,
    InvalidRecommendOutput,
    ScoringFailed,
    article_payload,
    build_prompt,
    context_hash,
    make_score_handler,
    parse_score_output,
    score_articles,
)

BASE = datetime(2026, 11, 1, tzinfo=UTC)


class FakeProvider(AIProvider):
    """入力の記事ごとに score_fn(id) を返す。responses を指定するとその順に返す。"""

    def __init__(self, score_fn=lambda i: 70, responses=None):
        self.score_fn = score_fn
        self.responses = list(responses) if responses is not None else None
        self.calls = []

    def generate(self, prompt, *, system_prompt=None, input_text=None):
        self.calls.append((prompt, json.loads(input_text)))
        if self.responses is not None:
            r = self.responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return AIResult(text=r)
        items = json.loads(input_text)
        out = [
            {"id": a["id"], "score": self.score_fn(a["id"]), "reason": f"理由{a['id']}"}
            for a in items
        ]
        return AIResult(text=json.dumps(out, ensure_ascii=False))


@pytest.fixture
def factory(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"db: {{path: {tmp_path / 'test.db'}}}\n", encoding="utf-8")
    s = load_settings(cfg)
    upgrade_db(s)
    engine = create_db_engine(s.db.path)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def session(factory):
    with factory() as sess:
        yield sess


@pytest.fixture
def feed(session):
    f = Feed(
        name="AWS What's New", url="https://aws.amazon.com/jp/about-aws/whats-new/recent/feed/"
    )
    session.add(f)
    session.commit()
    return f


def add_articles(session, feed, n, **kw):
    articles = [
        Article(
            feed_id=feed.id,
            guid=f"g{i}",
            title=f"Article {i}",
            content=f"<p>Body {i}</p>",
            published_at=BASE + timedelta(hours=i),
            **kw,
        )
        for i in range(n)
    ]
    session.add_all(articles)
    session.commit()
    return articles


def add_interest(session, text="AWS Lambda"):
    session.add(Interest(text=text))
    session.commit()


def rows(session):
    session.expire_all()
    return {
        r.article_id: r
        for r in session.scalars(select(ArticleRecommendation).order_by(ArticleRecommendation.id))
    }


# ---- 出力の検証 ----


def test_parse_output_valid_and_code_fence():
    text = '```json\n[{"id": 1, "score": 85, "reason": " 強く 関連\\nする "}]\n```'
    assert parse_score_output(text, {1}) == {1: (85, "強く 関連 する")}


@pytest.mark.parametrize(("raw", "expected"), [(-5, 0), (150, 100), (72.6, 73), (0, 0), (100, 100)])
def test_parse_output_clamps_score(raw, expected):
    text = json.dumps([{"id": 1, "score": raw, "reason": "r"}])
    assert parse_score_output(text, {1})[1][0] == expected


def test_parse_output_ignores_unknown_and_duplicate_ids():
    text = json.dumps(
        [
            {"id": 1, "score": 80, "reason": "先"},
            {"id": 99, "score": 90, "reason": "入力に無い"},
            {"id": 1, "score": 10, "reason": "重複"},
        ]
    )
    assert parse_score_output(text, {1, 2}) == {1: (80, "先")}


@pytest.mark.parametrize(
    "text",
    [
        "おすすめはありません",
        '{"id": 1, "score": 80, "reason": "r"}',
        '[{"id": 1, "score": "高い", "reason": "r"}]',
        '[{"id": 1, "reason": "r"}]',
        '[{"id": 1, "score": Infinity, "reason": "r"}]',
        '[{"id": 1, "score": NaN, "reason": "r"}]',
    ],
)
def test_parse_output_invalid(text):
    with pytest.raises(InvalidRecommendOutput):
        parse_score_output(text, {1})


# ---- 入力・プロンプト ----


def test_article_payload_uses_translation_and_strips_html(session, feed):
    a = Article(
        feed_id=feed.id,
        guid="x",
        title="Original",
        title_ja="日本語訳のタイトル",
        content="<p>English</p>",
        content_ja="<p>日本語の<b>本文</b></p>\n\n" + "あ" * 1000,
    )
    session.add(a)
    session.commit()
    p = article_payload(a)
    assert p["id"] == a.id
    assert p["title"] == "日本語訳のタイトル"
    assert p["feed"] == "AWS What's New"
    assert p["excerpt"].startswith("日本語の 本文 あ")
    assert "<" not in p["excerpt"]
    assert len(p["excerpt"]) == MAX_EXCERPT_CHARS


def test_prompt_includes_interest_context(session):
    add_interest(session, "生成AI")
    ctx = build_interest_context(session)
    prompt = build_prompt(ctx)
    assert "- 生成AI" in prompt
    assert "$interest_context" not in prompt


# ---- 採点・保存 ----


def test_scores_saved(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 3)
    provider = FakeProvider(score_fn=lambda i: 50 + i)
    assert score_articles(session, provider, articles, batch_size=10) == 3
    saved = rows(session)
    expected_hash = context_hash(build_interest_context(session))
    for a in articles:
        assert saved[a.id].score == 50 + a.id
        assert saved[a.id].reason == f"理由{a.id}"
        assert saved[a.id].context_hash == expected_hash
        assert saved[a.id].scored_at is not None
    # 入力は記事の配列
    _, payload = provider.calls[0]
    assert [p["id"] for p in payload] == [a.id for a in articles]


def test_rescore_overwrites(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 2)
    score_articles(session, FakeProvider(score_fn=lambda i: 30), articles, batch_size=10)
    first = rows(session)
    old_hash = first[articles[0].id].context_hash
    old_time = first[articles[0].id].scored_at
    add_interest(session, "Amazon Bedrock")  # 興味コンテキストが変わる

    score_articles(session, FakeProvider(score_fn=lambda i: 90), articles, batch_size=10)
    saved = rows(session)
    assert len(saved) == 2
    assert all(r.score == 90 for r in saved.values())
    assert saved[articles[0].id].context_hash != old_hash
    assert saved[articles[0].id].scored_at >= old_time


def test_empty_context_does_not_call_ai(session, feed):
    articles = add_articles(session, feed, 2)
    provider = FakeProvider()
    assert score_articles(session, provider, articles, batch_size=10) == 0
    assert provider.calls == []
    assert rows(session) == {}


def test_no_articles_does_not_call_ai(session):
    add_interest(session)
    provider = FakeProvider()
    assert score_articles(session, provider, [], batch_size=10) == 0
    assert provider.calls == []


def test_batches_split(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 7)
    provider = FakeProvider()
    assert score_articles(session, provider, articles, batch_size=3) == 7
    assert [len(p) for _, p in provider.calls] == [3, 3, 1]
    assert len(rows(session)) == 7


def test_missing_ids_left_unscored(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 3)
    text = json.dumps([{"id": articles[0].id, "score": 80, "reason": "r"}])
    assert score_articles(session, FakeProvider(responses=[text]), articles, batch_size=10) == 1
    assert set(rows(session)) == {articles[0].id}


def test_failed_batch_keeps_successful_batches(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 8)
    ok = lambda batch: json.dumps(  # noqa: E731
        [{"id": a.id, "score": 70, "reason": "r"} for a in batch]
    )
    provider = FakeProvider(
        responses=[ok(articles[0:2]), "不正な出力", AIError("タイムアウト"), ok(articles[6:8])]
    )
    with pytest.raises(ScoringFailed) as exc:
        score_articles(session, provider, articles, batch_size=2)
    assert exc.value.scored == 4
    assert "4 バッチ中 2 バッチの採点に失敗" in str(exc.value)
    assert "4 件は保存済み" in str(exc.value)
    # 失敗したバッチの後も続きのバッチを処理する
    assert len(provider.calls) == 4
    assert set(rows(session)) == {a.id for a in articles[0:2] + articles[6:8]}


def test_rate_limit_stops_remaining_batches(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 6)
    ok = json.dumps([{"id": a.id, "score": 70, "reason": "r"} for a in articles[0:2]])
    provider = FakeProvider(responses=[ok, RateLimitError("limit", reset_text="5pm")])
    with pytest.raises(RateLimitError):
        score_articles(session, provider, articles, batch_size=2)
    assert len(provider.calls) == 2
    assert set(rows(session)) == {a.id for a in articles[0:2]}


# ---- AIジョブ ----


def make_runner(factory, provider, batch_size=10):
    settings = RecommendSettings(batch_size=batch_size)
    return AIJobRunner(factory, provider, {JOB_KIND: make_score_handler(factory, settings)})


def test_job_scores_articles(factory, session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 3)
    ids = [a.id for a in articles] + [9999]  # 削除済みの記事は無視する
    job_id = enqueue_job(session, JOB_KIND, {"article_ids": ids}).id
    provider = FakeProvider()
    assert make_runner(factory, provider, batch_size=2).run_next()

    session.expire_all()
    job = session.get(AiJob, job_id)
    assert job.status == STATUS_SUCCEEDED
    assert job.result == {"requested": 4, "found": 3, "scored": 3}
    # 公開日時の新しい順に採点する
    assert [p["id"] for p in provider.calls[0][1]] == [articles[2].id, articles[1].id]
    assert len(rows(session)) == 3


def test_job_partial_failure_is_failed_but_keeps_results(factory, session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 2)
    ok = json.dumps([{"id": articles[1].id, "score": 70, "reason": "r"}])
    job_id = enqueue_job(session, JOB_KIND, {"article_ids": [a.id for a in articles]}).id
    assert make_runner(factory, FakeProvider(responses=[ok, "不正"]), batch_size=1).run_next()

    session.expire_all()
    job = session.get(AiJob, job_id)
    assert job.status == STATUS_FAILED
    assert "1 件は保存済み" in job.error
    assert set(rows(session)) == {articles[1].id}


def test_job_rate_limited(factory, session, feed):
    add_interest(session)
    articles = add_articles(session, feed, 1)
    job_id = enqueue_job(session, JOB_KIND, {"article_ids": [articles[0].id]}).id
    provider = FakeProvider(responses=[RateLimitError("limit")])
    assert make_runner(factory, provider).run_next()
    session.expire_all()
    assert is_rate_limited(session.get(AiJob, job_id))
