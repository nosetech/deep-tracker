"""サマリ用グループ。フィードグループと同じくGUIで管理するデータで、設定ファイルでは扱わない。"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deep_tracker.api.deps import get_session
from deep_tracker.db import Feed, FeedGroup, Summary, SummaryGroup, SummaryGroupMember
from deep_tracker.summary.groups import (
    FeedConflictError,
    check_members,
    conflicts_payload,
    format_conflicts,
    resolve_summary_group_feeds,
)

router = APIRouter(prefix="/summary-groups", tags=["summary-groups"])

SessionDep = Annotated[Session, Depends(get_session)]

ERROR_DUPLICATE_NAME = "duplicate_name"
ERROR_INVALID_NAME = "invalid_name"
ERROR_NOT_FOUND = "group_not_found"
ERROR_FEED_CONFLICT = "feed_conflict"
ERROR_MEMBER_NOT_FOUND = "member_not_found"


class SummaryGroupOut(BaseModel):
    id: int
    name: str
    position: int
    created_at: datetime
    feed_group_ids: list[int]
    feed_ids: list[int]
    # 対象フィード数（フィードグループ経由と直接登録の重複は1回だけ数える）
    feed_count: int


class SummaryGroupIn(BaseModel):
    name: str = Field(max_length=255)


class MembersIn(BaseModel):
    feed_group_ids: list[int] = []
    feed_ids: list[int] = []


def _error(status: int, code: str, message: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _get_group(session: Session, group_id: int) -> SummaryGroup:
    group = session.get(SummaryGroup, group_id)
    if group is None:
        raise _error(404, ERROR_NOT_FOUND, "サマリ用グループが見つかりません")
    return group


def _name(body: SummaryGroupIn) -> str:
    name = body.name.strip()
    if not name:
        raise _error(422, ERROR_INVALID_NAME, "グループ名を入力してください")
    return name


def _duplicate() -> HTTPException:
    return _error(409, ERROR_DUPLICATE_NAME, "同じ名前のサマリ用グループがすでにあります")


def _name_taken(session: Session, name: str, exclude_id: int | None = None) -> bool:
    """同じ名前があるか。大文字・小文字は区別しない（feed_groups と同じ）。"""
    key = name.casefold()
    return any(
        gid != exclude_id and other.casefold() == key
        for gid, other in session.execute(select(SummaryGroup.id, SummaryGroup.name))
    )


def _out(session: Session, group: SummaryGroup) -> SummaryGroupOut:
    members = session.scalars(
        select(SummaryGroupMember)
        .where(SummaryGroupMember.summary_group_id == group.id)
        .order_by(SummaryGroupMember.id)
    ).all()
    return SummaryGroupOut(
        id=group.id,
        name=group.name,
        position=group.position,
        created_at=group.created_at,
        feed_group_ids=[m.feed_group_id for m in members if m.feed_group_id is not None],
        feed_ids=[m.feed_id for m in members if m.feed_id is not None],
        feed_count=len(resolve_summary_group_feeds(session, group.id)),
    )


def _conflict(e: FeedConflictError) -> HTTPException:
    return _error(
        409,
        ERROR_FEED_CONFLICT,
        format_conflicts(e.conflicts),
        conflicts=conflicts_payload(e.conflicts),
    )


@router.get("", response_model=list[SummaryGroupOut])
def list_groups(session: SessionDep) -> list[SummaryGroupOut]:
    """サマリ用グループ一覧（position 順）。「その他」は含まない。"""
    groups = session.scalars(
        select(SummaryGroup).order_by(SummaryGroup.position, SummaryGroup.id)
    ).all()
    return [_out(session, g) for g in groups]


@router.post("", response_model=SummaryGroupOut, status_code=201)
def create_group(body: SummaryGroupIn, session: SessionDep) -> SummaryGroupOut:
    name = _name(body)
    if _name_taken(session, name):
        raise _duplicate()
    position = (session.scalar(select(func.max(SummaryGroup.position))) or 0) + 1
    group = SummaryGroup(name=name, position=position)
    session.add(group)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise _duplicate() from None
    return _out(session, group)


@router.patch("/{group_id}", response_model=SummaryGroupOut)
def rename_group(group_id: int, body: SummaryGroupIn, session: SessionDep) -> SummaryGroupOut:
    group = _get_group(session, group_id)
    name = _name(body)
    if _name_taken(session, name, exclude_id=group.id):
        raise _duplicate()
    group.name = name
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise _duplicate() from None
    return _out(session, group)


@router.delete("/{group_id}", status_code=204)
def delete_group(group_id: int, session: SessionDep) -> None:
    """サマリ用グループを削除する。

    フィード・フィードグループ・記事は残り、対象だったフィードは「その他」に戻る。
    グループのサマリ（履歴）は残し、「その他」の履歴に元のグループ名付きで出す
    （summary_group_id を外し、生成時に保存したグループ名を残す）。
    """
    group = _get_group(session, group_id)
    session.execute(
        update(Summary)
        .where(Summary.summary_group_id == group.id)
        .values(summary_group_id=None, summary_group_name=group.name)
    )
    session.execute(
        delete(SummaryGroupMember).where(SummaryGroupMember.summary_group_id == group.id)
    )
    session.delete(group)
    session.commit()


@router.put("/{group_id}/members", response_model=SummaryGroupOut)
def replace_members(group_id: int, body: MembersIn, session: SessionDep) -> SummaryGroupOut:
    """登録しているフィードグループ・フィードをまとめて置き換える。"""
    group = _get_group(session, group_id)
    feed_group_ids = list(dict.fromkeys(body.feed_group_ids))
    feed_ids = list(dict.fromkeys(body.feed_ids))
    found_groups = set(
        session.scalars(select(FeedGroup.id).where(FeedGroup.id.in_(feed_group_ids)))
    )
    found_feeds = set(session.scalars(select(Feed.id).where(Feed.id.in_(feed_ids))))
    if found_groups != set(feed_group_ids) or found_feeds != set(feed_ids):
        raise _error(422, ERROR_MEMBER_NOT_FOUND, "指定したフィードまたはグループが見つかりません")
    try:
        check_members(session, group.id, feed_group_ids, feed_ids)
    except FeedConflictError as e:
        raise _conflict(e) from None
    session.execute(
        delete(SummaryGroupMember).where(SummaryGroupMember.summary_group_id == group.id)
    )
    session.add_all(
        [SummaryGroupMember(summary_group_id=group.id, feed_group_id=i) for i in feed_group_ids]
        + [SummaryGroupMember(summary_group_id=group.id, feed_id=i) for i in feed_ids]
    )
    try:
        session.commit()
    except IntegrityError:
        # 同時更新などでUNIQUE制約に当たった場合
        session.rollback()
        raise _error(409, ERROR_FEED_CONFLICT, "別のサマリ用グループに登録済みです") from None
    return _out(session, group)
