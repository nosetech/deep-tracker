"""サマリの定期実行バッチ。launchd から `python -m deep_tracker.jobs.summary` として起動する。

`summary.interval`（daily / weekly / monthly）に応じて、直近に完了した暦期間（ローカル時刻の
0時区切り。週次は月曜始まり）を対象にサマリを生成する。起動は頻繁でよく、同一期間のサマリが
成功済み・実行中の場合は何もしない。失敗した場合はその場では再試行せず、次回の起動で再試行する。
同一期間で `MAX_FAILED_ATTEMPTS` 回連続して失敗したら、それ以降は再試行しない。
利用制限（RateLimitError）は失敗回数に数えず、残りのグループを呼び出さずに中断する。
次の期間に入るまで起動のたびに再試行し、通知は同一期間につき1回だけ届ける（送信失敗は再送）。
サマリ用グループがあれば「その他」とグループごとに順番に生成し、判定・失敗上限もグループごとに行う。
"""

import argparse
import json
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deep_tracker.ai import AIProvider, RateLimitError, create_provider
from deep_tracker.config import ConfigError, Settings, get_settings
from deep_tracker.config.models import SummaryInterval
from deep_tracker.db import (
    Summary,
    SummaryGroup,
    create_db_engine,
    make_session_factory,
    upgrade_db,
)
from deep_tracker.jobs.ai_jobs import STATUS_FAILED, STATUS_RUNNING, STATUS_SUCCEEDED
from deep_tracker.jobs.fetch import (
    AlreadyRunningError,
    single_instance,
)
from deep_tracker.logging_config import configure_logging
from deep_tracker.notify.slack import SlackNotifier
from deep_tracker.summary import generate_summary
from deep_tracker.summary.service import STATUS_RATE_LIMITED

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


def _label(group: SummaryGroup | None) -> str:
    return group.name if group is not None else "その他"


def _should_generate(
    session: Session, start: datetime, end: datetime, group: SummaryGroup | None
) -> bool:
    """この期間・グループのサマリを生成すべきか（生成済み・実行中・失敗上限ならスキップ）。"""
    gid = group.id if group is not None else None
    label = _label(group)
    rows = session.execute(
        select(Summary.status, func.count())
        .where(
            Summary.period_start == start,
            Summary.period_end == end,
            # 「その他」は、削除したグループのサマリ（名前が残っているもの）を含めない
            (Summary.summary_group_id.is_(None) & Summary.summary_group_name.is_(None))
            if gid is None
            else Summary.summary_group_id == gid,
        )
        .group_by(Summary.status)
    ).all()
    counts = {status: count for status, count in rows}
    if counts.get(STATUS_SUCCEEDED):
        logger.info("期間 %s〜%s のサマリ（%s）は生成済みのためスキップします", start, end, label)
        return False
    if counts.get(STATUS_RUNNING):
        logger.info("期間 %s〜%s のサマリ（%s）は実行中のためスキップします", start, end, label)
        return False
    failed = counts.get(STATUS_FAILED, 0)
    if failed >= MAX_FAILED_ATTEMPTS:
        logger.warning(
            "期間 %s〜%s のサマリ（%s）は %d 回失敗したため、再試行せずスキップします",
            start,
            end,
            label,
            failed,
        )
        return False
    if failed:
        logger.info(
            "期間 %s〜%s のサマリ（%s）は前回失敗したため再試行します（%d/%d 回失敗済み）",
            start,
            end,
            label,
            failed,
            MAX_FAILED_ATTEMPTS,
        )
    return True


def _was_rate_limited(session: Session, start: datetime, end: datetime) -> bool:
    """この期間のサマリが、以前の起動で利用制限に当たっているか（グループは問わない）。"""
    return (
        session.scalar(
            select(Summary.id)
            .where(
                Summary.period_start == start,
                Summary.period_end == end,
                Summary.status == STATUS_RATE_LIMITED,
            )
            .limit(1)
        )
        is not None
    )


def _discard_rate_limited(session: Session, start: datetime, end: datetime) -> None:
    """この期間の利用制限の記録を消す。通知を届けられなかったとき、次回の起動で再送するため。"""
    for summary in session.scalars(
        select(Summary).where(
            Summary.period_start == start,
            Summary.period_end == end,
            Summary.status == STATUS_RATE_LIMITED,
        )
    ):
        session.delete(summary)
    session.commit()


def run_scheduled_summary(
    session: Session,
    provider: AIProvider,
    settings: Settings,
    *,
    now: datetime | None = None,
    notifier: SlackNotifier | None = None,
) -> list[Summary]:
    """対象期間のサマリを、「その他」とサマリ用グループごとに、未生成なら生成する。

    生成したサマリのリストを返す（済み・実行中・失敗上限・記事なしのグループは含まない）。

    スキップ判定と失敗の上限は (期間, グループ) ごとに働く。あるグループで AI処理が失敗しても、
    status=failed のサマリを残して他のグループの生成を続け、最後に最初の例外を再送出する。
    失敗したサマリは次回の呼び出しで再試行し、同一期間・グループで
    MAX_FAILED_ATTEMPTS 回失敗したら止める。

    利用制限はどのグループにも共通なため、当たった時点で残りのグループを中断する。
    失敗回数には数えない。他の失敗が先にあればその例外を、なければ RateLimitError を送出する。
    """
    now = now or datetime.now().astimezone()
    start, end = summary_period(settings.summary.interval, now)
    notifier = notifier or SlackNotifier(settings)
    groups: list[SummaryGroup | None] = [
        None,
        *session.scalars(select(SummaryGroup).order_by(SummaryGroup.position, SummaryGroup.id)),
    ]
    generated: list[Summary] = []
    first_error: Exception | None = None
    already_rate_limited = _was_rate_limited(session, start, end)
    for group in groups:
        if not _should_generate(session, start, end, group):
            continue
        label = _label(group)
        try:
            summary = generate_summary(
                session, provider, start, end, group.id if group is not None else None
            )
        except RateLimitError as e:
            # 時間が経てば回復するため、ERROR ではなく WARNING で記録する
            logger.warning("利用制限のためサマリ（%s）の生成を中断します: %s", label, e)
            if settings.slack.notify_on_failure and not already_rate_limited:
                delivered = notifier.notify(
                    "利用制限のためサマリの生成を中断しました",
                    f"期間: {start:%Y-%m-%d}〜{end:%Y-%m-%d}\n{e}\n"
                    "次の期間に入るまで、定期実行のたびに再試行します"
                    "（この期間の利用制限の通知は今回のみです）",
                )
                # 記録は通知済みの目印を兼ねる。届かなければ残さない
                if not delivered:
                    _discard_rate_limited(session, start, end)
            first_error = first_error or e
            break
        except Exception as e:
            logger.exception("サマリ（%s）の生成に失敗しました", label)
            if settings.slack.notify_on_failure:
                title = "サマリの生成に失敗しました"
                if group is not None:
                    title = f"サマリの生成に失敗しました（{group.name}）"
                notifier.notify(title, f"期間: {start:%Y-%m-%d}〜{end:%Y-%m-%d}\n{e}")
            first_error = first_error or e
            continue
        if summary is not None and summary.status == STATUS_SUCCEEDED:
            generated.append(summary)
            lines = [f"期間: {start:%Y-%m-%d}〜{end:%Y-%m-%d} / 元記事 {len(summary.articles)} 件"]
            lines += [f"• {t}" for t in _topic_titles(summary)]
            title = "サマリを生成しました"
            if group is not None:
                title = f"サマリを生成しました（{group.name}）"
            notifier.notify(title, "\n".join(lines), path="/")
    if first_error is not None:
        raise first_error
    return generated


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
    except RateLimitError:
        logger.warning(
            "利用制限のためサマリの定期実行を中断しました。次の期間に入るまでは再試行します"
        )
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
