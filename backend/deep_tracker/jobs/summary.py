"""サマリの定期実行バッチ。launchd から `python -m deep_tracker.jobs.summary` として起動する。

`summary.interval`（daily / weekly / monthly）に応じて、直近に完了した暦期間（ローカル時刻の
0時区切り。週次は月曜始まり）を対象にサマリを生成する。起動は頻繁でよく、同一期間のサマリが
成功済み・実行中の場合は何もしない。失敗した場合はその場では再試行せず、次回の起動で再試行する。
同一期間で `MAX_FAILED_ATTEMPTS` 回連続して失敗したら、それ以降は再試行しない。
"""

import argparse
import json
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deep_tracker.ai import AIProvider, create_provider
from deep_tracker.config import ConfigError, Settings, get_settings
from deep_tracker.config.models import SummaryInterval
from deep_tracker.db import Summary, create_db_engine, make_session_factory, upgrade_db
from deep_tracker.jobs.ai_jobs import STATUS_FAILED, STATUS_RUNNING, STATUS_SUCCEEDED
from deep_tracker.jobs.fetch import (
    AlreadyRunningError,
    single_instance,
)
from deep_tracker.logging_config import configure_logging
from deep_tracker.notify.slack import SlackNotifier
from deep_tracker.summary import generate_summary

logger = logging.getLogger("deep_tracker.jobs.summary")


def _previous_month_start(first_of_month: datetime) -> datetime:
    last_day_of_prev = first_of_month - timedelta(days=1)
    return last_day_of_prev.replace(day=1)


def summary_period(interval: SummaryInterval, now: datetime) -> tuple[datetime, datetime]:
    """`now` 時点で直近に完了した期間 [start, end) を、UTC の aware datetime で返す。

    期間の区切りは `now` のタイムゾーン（ローカル時刻）の暦で決める。
    """
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if interval == SummaryInterval.DAILY:
        end, start = today, today - timedelta(days=1)
    elif interval == SummaryInterval.WEEKLY:
        end = today - timedelta(days=today.weekday())
        start = end - timedelta(days=7)
    else:
        end = today.replace(day=1)
        start = _previous_month_start(end)
    return start.astimezone(UTC), end.astimezone(UTC)


def next_summary_run(interval: SummaryInterval, now: datetime) -> datetime:
    """`now` 以降で最初に訪れる期間の区切り（ローカル時刻 0 時）を、`now` と同じタイムゾーンで返す。

    `summary_period()` の end（直近の区切り）の次の区切りにあたる。
    """
    _, end = summary_period(interval, now)
    end = end.astimezone(now.tzinfo)
    if interval == SummaryInterval.DAILY:
        nxt = end + timedelta(days=1)
    elif interval == SummaryInterval.WEEKLY:
        nxt = end + timedelta(days=7)
    else:
        nxt = (end.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt


# 同一期間で連続して失敗した場合に、再試行をやめる回数
MAX_FAILED_ATTEMPTS = 3
MAX_NOTIFIED_TOPICS = 10
MAX_TITLE_LENGTH = 80


def _topic_titles(summary: Summary) -> list[str]:
    """通知用のトピック見出し。不正な形でも例外にせず、メンション等を無効化する。"""
    try:
        topics = json.loads(summary.body or "{}")["topics"]
        titles = [str(t["title"]) for t in topics]
    except (ValueError, KeyError, TypeError):
        return []
    titles = [
        t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")[:MAX_TITLE_LENGTH]
        for t in titles
    ]
    if len(titles) > MAX_NOTIFIED_TOPICS:
        titles = [*titles[:MAX_NOTIFIED_TOPICS], f"ほか {len(titles) - MAX_NOTIFIED_TOPICS} 件"]
    return titles


def run_scheduled_summary(
    session: Session,
    provider: AIProvider,
    settings: Settings,
    *,
    now: datetime | None = None,
    notifier: SlackNotifier | None = None,
) -> Summary | None:
    """対象期間のサマリを未生成なら生成する。

    生成しなかった（済み・実行中・失敗上限・記事なし）場合は None。

    AI処理が失敗した場合は status=failed のサマリが残り、例外は再送出される。
    失敗したサマリは次回の呼び出しで再試行し、同一期間で MAX_FAILED_ATTEMPTS 回失敗したら止める。
    """
    now = now or datetime.now().astimezone()
    start, end = summary_period(settings.summary.interval, now)
    rows = session.execute(
        select(Summary.status, func.count())
        .where(Summary.period_start == start, Summary.period_end == end)
        .group_by(Summary.status)
    ).all()
    counts = {status: count for status, count in rows}
    if counts.get(STATUS_SUCCEEDED):
        logger.info("期間 %s〜%s のサマリは生成済みのためスキップします", start, end)
        return None
    if counts.get(STATUS_RUNNING):
        logger.info("期間 %s〜%s のサマリは実行中のためスキップします", start, end)
        return None
    failed = counts.get(STATUS_FAILED, 0)
    if failed >= MAX_FAILED_ATTEMPTS:
        logger.warning(
            "期間 %s〜%s のサマリは %d 回失敗したため、再試行せずスキップします",
            start,
            end,
            failed,
        )
        return None
    if failed:
        logger.info(
            "期間 %s〜%s のサマリは前回失敗したため再試行します（%d/%d 回失敗済み）",
            start,
            end,
            failed,
            MAX_FAILED_ATTEMPTS,
        )

    notifier = notifier or SlackNotifier(settings)
    try:
        summary = generate_summary(session, provider, start, end)
    except Exception as e:
        if settings.slack.notify_on_failure:
            notifier.notify(
                "サマリの生成に失敗しました", f"期間: {start:%Y-%m-%d}〜{end:%Y-%m-%d}\n{e}"
            )
        raise
    if summary is not None and summary.status == STATUS_SUCCEEDED:
        lines = [f"期間: {start:%Y-%m-%d}〜{end:%Y-%m-%d} / 元記事 {len(summary.articles)} 件"]
        lines += [f"• {t}" for t in _topic_titles(summary)]
        notifier.notify("サマリを生成しました", "\n".join(lines), path="/")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="サマリの定期実行バッチ")
    parser.add_argument(
        "--print-instance", action="store_true", help="設定の instance を表示して終了する"
    )
    args = parser.parse_args(argv)

    try:
        settings = get_settings()
    except ConfigError as e:
        print(f"設定エラー: {e}", file=sys.stderr)
        return 1
    if args.print_instance:
        print(settings.instance)
        return 0

    configure_logging(
        "summary.log", retention_days=settings.logging.retention_days, console=sys.stdout.isatty()
    )
    try:
        with single_instance(lock_path_for(settings)):
            upgrade_db(settings)
            engine = create_db_engine(settings.db.path)
            try:
                with make_session_factory(engine)() as session:
                    run_scheduled_summary(session, create_provider(settings.ai), settings)
            finally:
                engine.dispose()
    except AlreadyRunningError:
        logger.info("別のバッチが実行中のためスキップしました")
        return 0
    except Exception:
        # 失敗は summaries.status=failed と本ログに記録済み。自動リトライはしない
        logger.exception("サマリの定期実行が失敗しました")
        return 1
    return 0


def lock_path_for(settings: Settings) -> Path:
    return Path(settings.db.path).with_name("summary.lock")


if __name__ == "__main__":
    sys.exit(main())
