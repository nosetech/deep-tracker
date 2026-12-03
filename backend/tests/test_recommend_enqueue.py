"""新規記事の自動採点・再計算・古さの判定（#155）のテスト。"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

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
from deep_tracker.feeds import fetch_and_store, register_feed
from deep_tracker.interest import build_interest_context
from deep_tracker.jobs.ai_jobs import STATUS_SUCCEEDED
from deep_tracker.jobs.fetch import run_fetch
from deep_tracker.recommend import (
    JOB_KIND,
    RecommendDisabled,
    RescoreAlreadyRunning,
    context_hash,
    current_context_hash,
    enqueue_new_scoring,
    enqueue_rescore,
    stale_score_count,
)

NOW = datetime(2026, 11, 20, tzinfo=UTC)
AWS_URL = "https://aws.amazon.com/jp/about-aws/whats-new/recent/feed/"


@pytest.fixture
def settings(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"db: {{path: {tmp_path / 'test.db'}}}\n", encoding="utf-8")
    s = load_settings(cfg)
    upgrade_db(s)
    return s


@pytest.fixture
def session(settings):
    engine = create_db_engine(settings.db.path)
    with make_session_factory(engine)() as s:
        yield s
    engine.dispose()


@pytest.fixture
def feed(session):
    f = Feed(name="AWS", url=AWS_URL)
    session.add(f)
    session.commit()
    return f


def add_articles(session, feed, ages_days, prefix="a"):
    articles = [
        Article(
            feed_id=feed.id,
            guid=f"{prefix}{i}",
            title=f"Article {i}",
            content="<p>body</p>",
            published_at=NOW - timedelta(days=age),
        )
        for i, age in enumerate(ages_days)
    ]
    session.add_all(articles)
    session.commit()
    return articles


def add_interest(session, text="AWS Lambda"):
    session.add(Interest(text=text))
    session.commit()


def score_jobs(session):
    return list(session.scalars(select(AiJob).where(AiJob.kind == JOB_KIND).order_by(AiJob.id)))


def job_ids(session):
    return [i for j in score_jobs(session) for i in j.input["article_ids"]]


def test_new_scoring_picks_unscored_in_window_newest_first_up_to_limit(session, feed):
    add_interest(session)
    # 0: 1日前 / 1: 2日前 / 2: 3日前（採点済み） / 3: 20日前（期間外） / 4: 4日前
    articles = add_articles(session, feed, [1, 2, 3, 20, 4])
    session.add(
        ArticleRecommendation(article_id=articles[2].id, score=50, reason="r", context_hash="x")
    )
    session.commit()
    cfg = RecommendSettings(max_per_fetch=2, batch_size=1)
    assert enqueue_new_scoring(session, cfg, now=NOW) == 2
    assert job_ids(session) == [articles[0].id, articles[1].id]
    assert all("rescore" not in j.input for j in score_jobs(session))


def test_new_scoring_chunks_by_batch_size(session, feed):
    add_interest(session)
    add_articles(session, feed, [1, 2, 3, 4, 5])
    assert enqueue_new_scoring(session, RecommendSettings(batch_size=2), now=NOW) == 5
    assert [len(j.input["article_ids"]) for j in score_jobs(session)] == [2, 2, 1]


def test_new_scoring_skips_articles_in_active_jobs(session, feed):
    add_interest(session)
    add_articles(session, feed, [1, 2, 3])
    cfg = RecommendSettings()
    assert enqueue_new_scoring(session, cfg, now=NOW) == 3
    assert enqueue_new_scoring(session, cfg, now=NOW) == 0
    assert len(score_jobs(session)) == 1
    # 完了したジョブの記事は（未採点なら）再度対象になる
    score_jobs(session)[0].status = STATUS_SUCCEEDED
    session.commit()
    assert enqueue_new_scoring(session, cfg, now=NOW) == 3


def test_new_scoring_disabled_or_no_interest(session, feed):
    add_articles(session, feed, [1])
    assert enqueue_new_scoring(session, RecommendSettings(), now=NOW) == 0  # 興味コンテキストが空
    add_interest(session)
    assert enqueue_new_scoring(session, RecommendSettings(enabled=False), now=NOW) == 0
    assert score_jobs(session) == []


def test_rescore_enqueues_all_in_window_even_if_scored(session, feed):
    add_interest(session)
    articles = add_articles(session, feed, [1, 2, 3, 20, 4])
    session.add(
        ArticleRecommendation(article_id=articles[0].id, score=50, reason="r", context_hash="x")
    )
    session.commit()
    jobs = enqueue_rescore(session, RecommendSettings(batch_size=2), now=NOW)
    assert [len(j.input["article_ids"]) for j in jobs] == [2, 2]
    assert sorted(job_ids(session)) == sorted(a.id for a in articles if a.guid != "a3")
    assert all(j.input["rescore"] is True for j in jobs)


def test_rescore_rejects_duplicate_while_active(session, feed):
    add_interest(session)
    add_articles(session, feed, [1, 2])
    cfg = RecommendSettings()
    enqueue_rescore(session, cfg, now=NOW)
    with pytest.raises(RescoreAlreadyRunning):
        enqueue_rescore(session, cfg, now=NOW)
    # 完了後は再実行できる
    for j in score_jobs(session):
        j.status = STATUS_SUCCEEDED
    session.commit()
    assert len(enqueue_rescore(session, cfg, now=NOW)) == 1


def test_rescore_not_blocked_by_auto_jobs_but_excludes_their_articles(session, feed):
    add_interest(session)
    add_articles(session, feed, [1, 2])
    cfg = RecommendSettings()
    enqueue_new_scoring(session, cfg, now=NOW)  # 自動採点のジョブ（rescore ではない）
    assert enqueue_rescore(session, cfg, now=NOW) == []  # 全記事が投入済みなので追加なし


def test_rescore_disabled(session, feed):
    add_interest(session)
    add_articles(session, feed, [1])
    with pytest.raises(RecommendDisabled):
        enqueue_rescore(session, RecommendSettings(enabled=False), now=NOW)
    assert score_jobs(session) == []


def test_stale_when_interest_changes(session, feed):
    assert current_context_hash(session) is None
    assert stale_score_count(session) == 0
    add_interest(session)
    articles = add_articles(session, feed, [1, 2])
    current = context_hash(build_interest_context(session))
    assert current_context_hash(session) == current
    session.add_all(
        ArticleRecommendation(article_id=a.id, score=50, reason="r", context_hash=current)
        for a in articles
    )
    session.commit()
    assert stale_score_count(session) == 0
    add_interest(session, "Kubernetes")
    assert stale_score_count(session) == 2


def english_rss(n):
    items = "".join(
        f"<item><guid>en-{i}</guid><title>Feature {i} is available</title>"
        f"<link>https://example.com/{i}</link><description>Body {i}</description>"
        f"<pubDate>Mon, {5 + i:02d} Oct 2026 01:00:00 GMT</pubDate></item>"
        for i in range(n)
    )
    head = '<?xml version="1.0"?><rss version="2.0"><channel><title>EN</title>'
    return f"{head}{items}</channel></rss>".encode()


def client_for(content):
    return httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=content))
    )


def recent_settings(**kw):
    # テストの記事は固定日付なので、対象期間を十分長くする
    return RecommendSettings(window_days=3650, **kw)


def test_fetch_and_store_enqueues_scoring(session):
    add_interest(session)
    feed = Feed(name="EN", url="https://example.com/rss")
    session.add(feed)
    session.commit()
    fetch_and_store(session, feed, client=client_for(english_rss(3)), recommend=recent_settings())
    assert len(job_ids(session)) == 3
    # 再取得しても重複して投入されない
    fetch_and_store(session, feed, client=client_for(english_rss(3)), recommend=recent_settings())
    assert len(job_ids(session)) == 3


def test_register_feed_enqueues_scoring(session):
    add_interest(session)
    register_feed(
        session,
        "https://example.com/rss",
        None,
        client=client_for(english_rss(2)),
        recommend=recent_settings(),
    )
    assert len(job_ids(session)) == 2


def test_run_fetch_limits_total_across_feeds(session, settings):
    add_interest(session)
    session.add_all(
        [Feed(name="A", url="https://a.example/rss"), Feed(name="B", url="https://b.example/rss")]
    )
    session.commit()
    settings.recommend = recent_settings(max_per_fetch=4)
    run_fetch(session, settings, client=client_for(english_rss(3)))
    # 2フィード×3件=6件のうち、全体で4件まで
    assert len(job_ids(session)) == 4


def test_run_fetch_does_not_enqueue_when_disabled(session, settings):
    add_interest(session)
    session.add(Feed(name="A", url="https://a.example/rss"))
    session.commit()
    settings.recommend = recent_settings(enabled=False)
    run_fetch(session, settings, client=client_for(english_rss(3)))
    assert score_jobs(session) == []
