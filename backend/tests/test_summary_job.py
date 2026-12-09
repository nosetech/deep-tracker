import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from deep_tracker.ai import AIError, AIProvider, AIResult, RateLimitError
from deep_tracker.config import load_settings
from deep_tracker.config.models import SummaryInterval
from deep_tracker.db import (
    Article,
    Feed,
    FeedGroup,
    Summary,
    SummaryGroup,
    SummaryGroupMember,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.jobs.summary import (
    MAX_FAILED_ATTEMPTS,
    main,
    next_summary_run,
    run_scheduled_summary,
    summary_period,
)

JST = timezone(timedelta(hours=9))
# 2026-01-14(水) 10:00 JST
NOW = datetime(2026, 1, 14, 10, 0, tzinfo=JST)


class MockProvider(AIProvider):
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def generate(self, prompt, *, system_prompt=None, input_text=None):
        self.calls += 1
        if self.fail:
            raise AIError("失敗しました")
        ids = [a["id"] for a in json.loads(input_text)]
        body = {"overview": "o", "topics": [{"title": "t", "summary": "s", "article_ids": ids}]}
        return AIResult(text=json.dumps(body))


class FakeNotifier:
    def __init__(self):
        self.sent = []
        self.bodies = []

    def notify(self, title, body=None, path=None):
        self.sent.append(title)
        self.bodies.append(body)
        return True


@pytest.fixture
def env(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"db: {{path: {tmp_path / 'test.db'}}}\n", encoding="utf-8")
    settings = load_settings(cfg)
    upgrade_db(settings)
    engine = create_db_engine(settings.db.path)
    with make_session_factory(engine)() as session:
        feed = Feed(name="f", url="https://example.com/feed")
        session.add(feed)
        session.flush()
        # 直近の完了週（2026-01-05〜01-12 JST）に収まる記事
        session.add(
            Article(
                feed=feed,
                guid="a",
                title="A",
                content="c",
                url="https://example.com/a",
                published_at=datetime(2026, 1, 7, tzinfo=UTC),
            )
        )
        session.commit()
        yield session, settings
    engine.dispose()


@pytest.mark.parametrize(
    ("interval", "start", "end"),
    [
        (SummaryInterval.DAILY, datetime(2026, 1, 12, 15), datetime(2026, 1, 13, 15)),
        (SummaryInterval.WEEKLY, datetime(2026, 1, 4, 15), datetime(2026, 1, 11, 15)),
        (SummaryInterval.MONTHLY, datetime(2025, 11, 30, 15), datetime(2025, 12, 31, 15)),
    ],
)
def test_summary_period(interval, start, end):
    now = datetime(2026, 1, 14, 10, 0, tzinfo=JST)
    got = summary_period(interval, now)
    assert got == (start.replace(tzinfo=UTC), end.replace(tzinfo=UTC))


@pytest.mark.parametrize(
    ("interval", "now", "expected"),
    [
        (SummaryInterval.DAILY, datetime(2026, 1, 14, 10, 0), datetime(2026, 1, 15)),
        (SummaryInterval.DAILY, datetime(2026, 1, 14, 0, 0), datetime(2026, 1, 15)),
        # 2026-01-12 は月曜
        (SummaryInterval.WEEKLY, datetime(2026, 1, 12, 0, 0), datetime(2026, 1, 19)),
        (SummaryInterval.WEEKLY, datetime(2026, 1, 12, 12, 0), datetime(2026, 1, 19)),
        (SummaryInterval.WEEKLY, datetime(2026, 1, 14, 10, 0), datetime(2026, 1, 19)),
        (SummaryInterval.WEEKLY, datetime(2026, 1, 18, 23, 59), datetime(2026, 1, 19)),
        (SummaryInterval.MONTHLY, datetime(2026, 1, 1, 0, 0), datetime(2026, 2, 1)),
        (SummaryInterval.MONTHLY, datetime(2026, 1, 31, 23, 59), datetime(2026, 2, 1)),
        (SummaryInterval.MONTHLY, datetime(2026, 12, 15, 9, 0), datetime(2027, 1, 1)),
    ],
)
def test_next_summary_run(interval, now, expected):
    got = next_summary_run(interval, now.replace(tzinfo=JST))
    assert got == expected.replace(tzinfo=JST)
    assert got.utcoffset() == JST.utcoffset(None)


def test_generates_once_per_period(env):
    session, settings = env
    provider, notifier = MockProvider(), FakeNotifier()
    first = run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert [x.status for x in first] == ["succeeded"]
    assert run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier) == []
    assert provider.calls == 1
    assert notifier.sent == ["サマリを生成しました"]


def test_next_period_generates_again(env):
    session, settings = env
    provider = MockProvider()
    run_scheduled_summary(session, provider, settings, now=NOW, notifier=FakeNotifier())
    run_scheduled_summary(
        session, provider, settings, now=NOW + timedelta(days=7), notifier=FakeNotifier()
    )
    # 次の週は記事が無いため生成されない（AI呼び出しも増えない）
    assert provider.calls == 1
    assert len(session.scalars(select(Summary)).all()) == 1


def test_failure_is_recorded_and_not_retried_immediately(env):
    session, settings = env
    provider, notifier = MockProvider(fail=True), FakeNotifier()
    with pytest.raises(AIError):
        run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert session.scalars(select(Summary)).one().status == "failed"
    assert notifier.sent == ["サマリの生成に失敗しました"]
    # その場では再試行しない（1回の実行でAI呼び出しは1回）
    assert provider.calls == 1


def test_failed_summary_is_retried_on_next_run(env, caplog):
    session, settings = env
    notifier = FakeNotifier()
    with pytest.raises(AIError):
        run_scheduled_summary(
            session, MockProvider(fail=True), settings, now=NOW, notifier=notifier
        )
    provider = MockProvider()
    with caplog.at_level("INFO", logger="deep_tracker.jobs.summary"):
        result = run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert [x.status for x in result] == ["succeeded"]
    assert provider.calls == 1
    assert "再試行します" in caplog.text
    assert "生成済み" not in caplog.text


def test_retry_stops_after_max_failed_attempts(env, caplog):
    session, settings = env
    provider, notifier = MockProvider(fail=True), FakeNotifier()
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(AIError):
            run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert provider.calls == MAX_FAILED_ATTEMPTS
    with caplog.at_level("INFO", logger="deep_tracker.jobs.summary"):
        assert run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier) == []
    assert provider.calls == MAX_FAILED_ATTEMPTS
    assert "失敗したため、再試行せずスキップします" in caplog.text
    assert "生成済み" not in caplog.text


def test_succeeded_skip_log_says_generated(env, caplog):
    session, settings = env
    run_scheduled_summary(session, MockProvider(), settings, now=NOW, notifier=FakeNotifier())
    with caplog.at_level("INFO", logger="deep_tracker.jobs.summary"):
        run_scheduled_summary(session, MockProvider(), settings, now=NOW, notifier=FakeNotifier())
    assert "生成済みのためスキップします" in caplog.text


def test_success_notification_lists_topics(env):
    session, settings = env
    notifier = FakeNotifier()
    run_scheduled_summary(session, MockProvider(), settings, now=NOW, notifier=notifier)
    assert "• t" in notifier.bodies[0]


def test_failure_notification_can_be_disabled(env, tmp_path):
    session, _ = env
    cfg = tmp_path / "off.yaml"
    cfg.write_text("slack: {notify_on_failure: false}\n", encoding="utf-8")
    notifier = FakeNotifier()
    with pytest.raises(AIError):
        run_scheduled_summary(
            session, MockProvider(fail=True), load_settings(cfg), now=NOW, notifier=notifier
        )
    assert notifier.sent == []


def test_topic_titles_tolerate_malformed_body():
    from deep_tracker.jobs.summary import _topic_titles

    assert _topic_titles(Summary(body="[1]")) == []
    assert _topic_titles(Summary(body='{"topics": null}')) == []
    assert _topic_titles(Summary(body='{"topics": [{}]}')) == []
    assert _topic_titles(Summary(body='{"topics": [{"title": "<!channel>"}]}')) == [
        "&lt;!channel&gt;"
    ]


def _add_feed_with_article(session, name, guid, group=None):
    feed = Feed(name=name, url=f"https://example.com/{guid}", group=group)
    session.add(feed)
    session.flush()
    session.add(
        Article(
            feed=feed,
            guid=guid,
            title=name,
            content="c",
            url=f"https://example.com/{guid}/a",
            published_at=datetime(2026, 1, 7, tzinfo=UTC),
        )
    )
    session.commit()
    return feed


@pytest.fixture
def grouped(env):
    """その他のフィード f、AI（x を直接登録）、Cloud（フィードグループ経由で y）。"""
    session, settings = env
    x = _add_feed_with_article(session, "x", "x")
    fg = FeedGroup(name="cloud-feeds")
    session.add(fg)
    session.flush()
    _add_feed_with_article(session, "y", "y", group=fg)
    ai = SummaryGroup(name="AI", position=1)
    cloud = SummaryGroup(name="Cloud", position=2)
    session.add_all([ai, cloud])
    session.flush()
    session.add_all(
        [
            SummaryGroupMember(summary_group_id=ai.id, feed_id=x.id),
            SummaryGroupMember(summary_group_id=cloud.id, feed_group_id=fg.id),
        ]
    )
    session.commit()
    return session, settings, ai, cloud


def test_generates_per_group_and_others(grouped):
    session, settings, ai, cloud = grouped
    provider, notifier = MockProvider(), FakeNotifier()
    result = run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert provider.calls == 3
    assert [s.summary_group_id for s in result] == [None, ai.id, cloud.id]
    # 各サマリの元記事は、そのグループの対象フィードの記事だけ
    assert [[a.feed.name for a in s.articles] for s in result] == [["f"], ["x"], ["y"]]
    assert notifier.sent == [
        "サマリを生成しました",
        "サマリを生成しました（AI）",
        "サマリを生成しました（Cloud）",
    ]


def test_group_skip_and_failure_limit_are_per_group(grouped):
    session, settings, ai, cloud = grouped

    class FailForAi(MockProvider):
        def generate(self, prompt, *, system_prompt=None, input_text=None):
            if "「AI」カテゴリ" in prompt:
                self.calls += 1
                raise AIError("失敗")
            return super().generate(prompt, system_prompt=system_prompt, input_text=input_text)

    notifier = FakeNotifier()
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(AIError):
            run_scheduled_summary(session, FailForAi(), settings, now=NOW, notifier=notifier)
    # AI が失敗しても、その他と Cloud は1回目で生成され、以降はスキップされる
    statuses = {(s.summary_group_id, s.status) for s in session.scalars(select(Summary)).all()}
    assert statuses == {(None, "succeeded"), (cloud.id, "succeeded"), (ai.id, "failed")}
    assert notifier.sent.count("サマリの生成に失敗しました（AI）") == MAX_FAILED_ATTEMPTS
    # 上限に達したグループは再試行されず、例外にもならない
    provider = FailForAi()
    assert run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier) == []
    assert provider.calls == 0


def test_group_without_articles_is_not_generated(grouped):
    session, settings, ai, cloud = grouped
    empty = SummaryGroup(name="Empty", position=3)
    session.add(empty)
    session.commit()
    provider = MockProvider()
    run_scheduled_summary(session, provider, settings, now=NOW, notifier=FakeNotifier())
    assert provider.calls == 3
    assert empty.id not in {s.summary_group_id for s in session.scalars(select(Summary))}


def test_deleted_group_summary_does_not_block_others(grouped):
    """削除したグループのサマリ（名前だけ残っている）は、「その他」の生成済み判定に含めない。"""
    session, settings, ai, cloud = grouped
    start, end = summary_period(settings.summary.interval, NOW)
    session.add(
        Summary(
            period_start=start,
            period_end=end,
            status="succeeded",
            summary_group_id=None,
            summary_group_name="Deleted",
        )
    )
    session.commit()
    result = run_scheduled_summary(
        session, MockProvider(), settings, now=NOW, notifier=FakeNotifier()
    )
    assert [s.summary_group_id for s in result] == [None, ai.id, cloud.id]


class RateLimitedProvider(MockProvider):
    def generate(self, prompt, *, system_prompt=None, input_text=None):
        self.calls += 1
        raise RateLimitError("You've hit your limit · resets 11:30am (Asia/Tokyo)")


def test_rate_limit_does_not_consume_attempts(env):
    session, settings = env
    provider, notifier = RateLimitedProvider(), FakeNotifier()
    for _ in range(MAX_FAILED_ATTEMPTS + 1):
        with pytest.raises(RateLimitError):
            run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert provider.calls == MAX_FAILED_ATTEMPTS + 1
    assert {s.status for s in session.scalars(select(Summary))} == {"rate_limited"}
    # 通知は期間につき1回だけで、解除予定を含む
    assert notifier.sent == ["利用制限のためサマリの生成を中断しました"]
    assert "resets 11:30am" in notifier.bodies[0]
    result = run_scheduled_summary(
        session, MockProvider(), settings, now=NOW, notifier=FakeNotifier()
    )
    assert [x.status for x in result] == ["succeeded"]


def test_rate_limit_stops_remaining_groups(grouped):
    session, settings, ai, cloud = grouped
    provider = RateLimitedProvider()
    with pytest.raises(RateLimitError):
        run_scheduled_summary(session, provider, settings, now=NOW, notifier=FakeNotifier())
    assert provider.calls == 1


def test_earlier_error_is_raised_even_if_rate_limited_later(grouped):
    session, settings, ai, cloud = grouped

    class FailThenLimit(RateLimitedProvider):
        def generate(self, prompt, *, system_prompt=None, input_text=None):
            if self.calls == 0:
                self.calls += 1
                raise AIError("失敗")
            return super().generate(prompt, system_prompt=system_prompt, input_text=input_text)

    provider, notifier = FailThenLimit(), FakeNotifier()
    with pytest.raises(AIError, match="失敗"):
        run_scheduled_summary(session, provider, settings, now=NOW, notifier=notifier)
    assert provider.calls == 2
    assert notifier.sent == [
        "サマリの生成に失敗しました",
        "利用制限のためサマリの生成を中断しました",
    ]


def test_rate_limit_notification_can_be_disabled(env, tmp_path):
    session, _ = env
    cfg = tmp_path / "off.yaml"
    cfg.write_text("slack: {notify_on_failure: false}\n", encoding="utf-8")
    notifier = FakeNotifier()
    with pytest.raises(RateLimitError):
        run_scheduled_summary(
            session, RateLimitedProvider(), load_settings(cfg), now=NOW, notifier=notifier
        )
    assert notifier.sent == []


def test_main_treats_rate_limit_as_warning(env, monkeypatch, caplog):
    _, settings = env
    module = "deep_tracker.jobs.summary"

    def raise_rate_limit(*args, **kwargs):
        raise RateLimitError("limit")

    monkeypatch.setattr(f"{module}.get_settings", lambda: settings)
    monkeypatch.setattr(f"{module}.configure_logging", lambda *a, **k: None)
    monkeypatch.setattr(f"{module}.run_scheduled_summary", raise_rate_limit)
    with caplog.at_level("INFO", logger=module):
        assert main([]) == 0
    assert "利用制限のため" in caplog.text
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_rate_limit_notification_is_resent_until_delivered(env):
    session, settings = env

    class FailingNotifier(FakeNotifier):
        def notify(self, title, body=None, path=None):
            super().notify(title, body, path)
            return False

    failing, working = FailingNotifier(), FakeNotifier()
    for notifier in (failing, working, working):
        with pytest.raises(RateLimitError):
            run_scheduled_summary(
                session, RateLimitedProvider(), settings, now=NOW, notifier=notifier
            )
    assert len(failing.sent) == 1
    assert len(working.sent) == 1
