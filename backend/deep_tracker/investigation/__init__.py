"""調査指示（記事に対する調査依頼issueの作成）。

状態遷移: drafting → drafted → creating → created。失敗は failed、キャンセルは cancelled。
"""

import logging

from sqlalchemy import update
from sqlalchemy.orm import Session

from deep_tracker.db import Investigation
from deep_tracker.db.models import utcnow

logger = logging.getLogger("deep_tracker.investigation")

STATUS_DRAFTING = "drafting"
STATUS_DRAFTED = "drafted"
STATUS_CREATING = "creating"
STATUS_CREATED = "created"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUSES = (
    STATUS_DRAFTING,
    STATUS_DRAFTED,
    STATUS_CREATING,
    STATUS_CREATED,
    STATUS_FAILED,
    STATUS_CANCELLED,
)

INTERRUPTED_ERROR = "アプリの再起動により中断されました"
INTERRUPTED_CREATING_ERROR = (
    "アプリの再起動によりissueの作成が中断されました。"
    "issueが作成済みか GitHub 上で確認してください（作成済みなら再承認しないでください）"
)


def recover_interrupted_investigations(session: Session) -> int:
    """再起動時に、計画作成中・issue作成中のまま残った調査指示を失敗として整理する。"""
    result = session.execute(
        update(Investigation)
        .where(Investigation.status == STATUS_DRAFTING)
        .values(status=STATUS_FAILED, error=INTERRUPTED_ERROR, updated_at=utcnow())
    )
    # issue作成中の中断は、作成済みか分からないため確認を促す（自動判定しない）
    creating = session.execute(
        update(Investigation)
        .where(Investigation.status == STATUS_CREATING)
        .values(status=STATUS_FAILED, error=INTERRUPTED_CREATING_ERROR, updated_at=utcnow())
    )
    session.commit()
    count = result.rowcount + creating.rowcount
    if count:
        logger.warning("中断された調査指示 %d 件を失敗として整理しました", count)
    return count
