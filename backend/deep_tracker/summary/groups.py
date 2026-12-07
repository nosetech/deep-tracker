"""サマリ用グループの所属解決と重複チェック。

サマリ用グループの対象フィード = 直接登録したフィード ∪ 登録したフィードグループに属するフィード。
1つのフィードは1つのサマリ用グループにしか属せない。どれにも属さないフィードは「その他」。
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from deep_tracker.db import Feed, SummaryGroup, SummaryGroupMember


@dataclass(frozen=True)
class FeedConflict:
    feed_id: int
    feed_name: str
    # すでにそのフィードを対象にしているサマリ用グループ
    summary_group_id: int
    summary_group_name: str


class FeedConflictError(Exception):
    def __init__(self, conflicts: list[FeedConflict]) -> None:
        self.conflicts = conflicts
        super().__init__(format_conflicts(conflicts))


def format_conflicts(conflicts: list[FeedConflict]) -> str:
    items = "、".join(f"「{c.feed_name}」（{c.summary_group_name}）" for c in conflicts)
    return f"別のサマリ用グループに登録済みのフィードがあります: {items}"


def conflicts_payload(conflicts: list[FeedConflict]) -> list[dict[str, int | str]]:
    """409 レスポンスの `conflicts` に入れる値。"""
    return [
        {
            "feed_id": c.feed_id,
            "feed_name": c.feed_name,
            "summary_group_id": c.summary_group_id,
            "summary_group_name": c.summary_group_name,
        }
        for c in conflicts
    ]


def feed_group_map(session: Session) -> dict[int, int]:
    """feed_id -> 所属しているサマリ用グループID（直接登録を優先）。"""
    mapping: dict[int, int] = {}
    members = session.scalars(select(SummaryGroupMember).order_by(SummaryGroupMember.id)).all()
    for m in members:
        if m.feed_group_id is not None:
            for feed_id in session.scalars(select(Feed.id).where(Feed.group_id == m.feed_group_id)):
                mapping.setdefault(feed_id, m.summary_group_id)
    for m in members:
        if m.feed_id is not None:
            mapping[m.feed_id] = m.summary_group_id
    return mapping


def resolve_summary_group_feeds(session: Session, summary_group_id: int | None) -> set[int]:
    """サマリ用グループの対象フィードID。None は「その他」（どのグループにも属さないフィード）。"""
    mapping = feed_group_map(session)
    if summary_group_id is None:
        return {fid for fid in session.scalars(select(Feed.id)) if fid not in mapping}
    return {fid for fid, gid in mapping.items() if gid == summary_group_id}


def check_members(
    session: Session, summary_group_id: int, feed_group_ids: list[int], feed_ids: list[int]
) -> None:
    """登録内容（置き換え後）が他のサマリ用グループと重複していたら FeedConflictError。"""
    names = dict(session.execute(select(SummaryGroup.id, SummaryGroup.name)).all())
    others = {fid: gid for fid, gid in feed_group_map(session).items() if gid != summary_group_id}
    proposed = set(feed_ids)
    if feed_group_ids:
        proposed |= set(session.scalars(select(Feed.id).where(Feed.group_id.in_(feed_group_ids))))
    conflicts = _conflicts(session, proposed, others, names)
    if conflicts:
        raise FeedConflictError(conflicts)


def check_feed_group_change(session: Session, feed: Feed, new_group_id: int | None) -> None:
    """フィードの所属フィードグループを変えたとき、サマリ用グループの所属が食い違わないか。

    直接登録されているサマリ用グループと、移動先のフィードグループが登録されている
    サマリ用グループが異なる場合に FeedConflictError。
    """
    if new_group_id is None:
        return
    rows = session.execute(
        select(SummaryGroupMember.feed_id, SummaryGroupMember.summary_group_id).where(
            (SummaryGroupMember.feed_id == feed.id)
            | (SummaryGroupMember.feed_group_id == new_group_id)
        )
    ).all()
    direct = next((gid for fid, gid in rows if fid is not None), None)
    via_group = next((gid for fid, gid in rows if fid is None), None)
    if direct is None or via_group is None or direct == via_group:
        return
    name = session.scalar(select(SummaryGroup.name).where(SummaryGroup.id == direct))
    raise FeedConflictError([FeedConflict(feed.id, feed.name, direct, name or "")])


def _conflicts(
    session: Session, proposed: set[int], others: dict[int, int], names: dict[int, str]
) -> list[FeedConflict]:
    hit = sorted(fid for fid in proposed if fid in others)
    if not hit:
        return []
    feed_names = dict(session.execute(select(Feed.id, Feed.name).where(Feed.id.in_(hit))).all())
    return [FeedConflict(fid, feed_names[fid], others[fid], names[others[fid]]) for fid in hit]
