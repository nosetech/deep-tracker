from datetime import datetime
from typing import Annotated
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deep_tracker.api.deps import get_http_client, get_session
from deep_tracker.config import get_settings
from deep_tracker.db import Article, Feed, FeedGroup
from deep_tracker.feeds import (
    FeedParseError,
    change_feed_url,
    describe_error,
    fetch_and_store,
    register_feed,
)
from deep_tracker.summary.groups import (
    FeedConflictError,
    check_feed_group_change,
    conflicts_payload,
    format_conflicts,
)

router = APIRouter(prefix="/feeds", tags=["feeds"])

SessionDep = Annotated[Session, Depends(get_session)]
ClientDep = Annotated[httpx.Client | None, Depends(get_http_client)]

# フィード追加時のエラー種別（GUIがエラー表示を出し分ける）
ERROR_INVALID_URL = "invalid_url"
ERROR_DUPLICATE_URL = "duplicate_url"
ERROR_FETCH_FAILED = "fetch_failed"
ERROR_NOT_A_FEED = "not_a_feed"
ERROR_NOT_FOUND = "feed_not_found"
ERROR_GROUP_NOT_FOUND = "group_not_found"


class FeedOut(BaseModel):
    id: int
    name: str
    url: str
    enabled: bool
    # フィード個別の設定。None は設定ファイルの既定値を使う
    fetch_interval_minutes: int | None
    effective_fetch_interval_minutes: int
    article_count: int
    unread_count: int
    created_at: datetime
    last_fetched_at: datetime | None
    # 未取得は None
    last_fetch_ok: bool | None
    last_fetch_error: str | None
    # 所属グループ。None は未分類
    group_id: int | None


class FeedCreate(BaseModel):
    url: str
    # 省略時はフィードのタイトルを使う
    name: str | None = Field(default=None, max_length=255)
    # 所属グループ。省略・null は未分類
    group_id: int | None = None


class FeedUpdate(BaseModel):
    """送られたフィールドだけ更新する。fetch_interval_minutes に null を送ると既定値に戻す。"""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    fetch_interval_minutes: int | None = Field(default=None, ge=1)
    enabled: bool | None = None
    # 変更時は新URLを取得・解析できることを確認してから付け替える
    url: str | None = None
    # null を送ると未分類にする
    group_id: int | None = None


class FetchOut(BaseModel):
    added: int
    feed: FeedOut


def _error(status: int, code: str, message: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _fetch_failed(exc: httpx.HTTPError) -> HTTPException:
    """取得の失敗（接続失敗・タイムアウト・HTTPエラー）を fetch_failed にする。

    reason は http_status / timeout / connect / other のいずれか。HTTPエラーのときは http_status に
    ステータスコードを入れる（画面が429などに応じた案内を出し分けるため）。
    """
    if isinstance(exc, httpx.HTTPStatusError):
        reason, status = "http_status", exc.response.status_code
    elif isinstance(exc, httpx.TimeoutException):
        reason, status = "timeout", None
    elif isinstance(exc, httpx.ConnectError):
        reason, status = "connect", None
    else:
        # リダイレクトの繰り返し・応答の途中切断など
        reason, status = "other", None
    return _error(422, ERROR_FETCH_FAILED, describe_error(exc), reason=reason, http_status=status)


def _validate_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or len(url) > 2048:
        raise _error(
            422, ERROR_INVALID_URL, "http:// または https:// で始まるURLを入力してください"
        )
    return url


def _feed_out(session: Session, feed: Feed) -> FeedOut:
    article_count, unread_count = session.execute(
        select(
            func.count(Article.id),
            func.coalesce(func.sum(case((Article.is_read.is_(False), 1), else_=0)), 0),
        ).where(Article.feed_id == feed.id)
    ).one()
    return _build_out(feed, article_count, unread_count)


def _build_out(feed: Feed, article_count: int, unread_count: int) -> FeedOut:
    return FeedOut(
        id=feed.id,
        name=feed.name,
        url=feed.url,
        enabled=feed.enabled,
        fetch_interval_minutes=feed.fetch_interval_minutes,
        effective_fetch_interval_minutes=(
            feed.fetch_interval_minutes or get_settings().feed.fetch_interval_minutes
        ),
        article_count=article_count,
        unread_count=unread_count,
        created_at=feed.created_at,
        last_fetched_at=feed.last_fetched_at,
        last_fetch_ok=feed.last_fetch_ok,
        last_fetch_error=feed.last_fetch_error,
        group_id=feed.group_id,
    )


def _wake_ai_runner(request: Request) -> None:
    """取得で翻訳ジョブを投入した場合に備え、AIジョブの実行を起こす。"""
    runner = getattr(request.app.state, "ai_runner", None)
    if runner is not None:
        runner.notify()


def _validate_group(session: Session, group_id: int | None) -> int | None:
    if group_id is not None and session.get(FeedGroup, group_id) is None:
        raise _error(422, ERROR_GROUP_NOT_FOUND, "指定したグループが見つかりません")
    return group_id


def _check_summary_group(session: Session, feed: Feed, group_id: int | None) -> None:
    """所属フィードグループの変更で、サマリ用グループの所属が食い違う場合は 409。"""
    try:
        check_feed_group_change(session, feed, group_id)
    except FeedConflictError as e:
        raise _error(
            409,
            "feed_conflict",
            format_conflicts(e.conflicts),
            conflicts=conflicts_payload(e.conflicts),
        ) from None


def _get_feed(session: Session, feed_id: int) -> Feed:
    feed = session.get(Feed, feed_id)
    if feed is None:
        raise _error(404, ERROR_NOT_FOUND, "フィードが見つかりません")
    return feed


@router.get("", response_model=list[FeedOut])
def list_feeds(session: SessionDep) -> list[FeedOut]:
    counts = (
        select(
            Article.feed_id,
            func.count(Article.id).label("total"),
            func.sum(case((Article.is_read.is_(False), 1), else_=0)).label("unread"),
        )
        .group_by(Article.feed_id)
        .subquery()
    )
    rows = session.execute(
        select(Feed, counts.c.total, counts.c.unread)
        .outerjoin(counts, counts.c.feed_id == Feed.id)
        .order_by(Feed.id)
    ).all()
    return [_build_out(feed, total or 0, unread or 0) for feed, total, unread in rows]


@router.post("", response_model=FeedOut, status_code=201)
def create_feed(
    body: FeedCreate, request: Request, session: SessionDep, client: ClientDep
) -> FeedOut:
    url = _validate_url(body.url)
    if session.scalar(select(Feed.id).where(Feed.url == url)) is not None:
        raise _error(409, ERROR_DUPLICATE_URL, "このフィードは既に登録されています")
    name = body.name.strip() if body.name else None
    group_id = _validate_group(session, body.group_id)
    try:
        feed = register_feed(
            session,
            url,
            name or None,
            client=client,
            translation=get_settings().translation,
            recommend=get_settings().recommend,
            group_id=group_id,
        )
    except IntegrityError:
        # 重複チェックと登録の間に同じURLが登録された場合
        session.rollback()
        raise _error(409, ERROR_DUPLICATE_URL, "このフィードは既に登録されています") from None
    except httpx.HTTPError as exc:
        raise _fetch_failed(exc) from exc
    except FeedParseError as exc:
        raise _error(422, ERROR_NOT_A_FEED, describe_error(exc)) from exc
    _wake_ai_runner(request)
    return _feed_out(session, feed)


@router.patch("/{feed_id}", response_model=FeedOut)
def update_feed(
    feed_id: int, body: FeedUpdate, request: Request, session: SessionDep, client: ClientDep
) -> FeedOut:
    feed = _get_feed(session, feed_id)
    sent = body.model_fields_set
    new_url = _validate_url(body.url) if "url" in sent and body.url is not None else None
    if "name" in sent and not (body.name or "").strip():
        raise _error(422, "invalid_name", "名称を空にはできません")
    if "group_id" in sent:
        _validate_group(session, body.group_id)
        _check_summary_group(session, feed, body.group_id)
    if new_url is not None and new_url != feed.url:
        other = session.scalar(select(Feed.id).where(Feed.url == new_url, Feed.id != feed.id))
        if other is not None:
            raise _error(409, ERROR_DUPLICATE_URL, "このフィードは既に登録されています")
        try:
            change_feed_url(
                session,
                feed,
                new_url,
                client=client,
                translation=get_settings().translation,
                recommend=get_settings().recommend,
            )
        except IntegrityError:
            session.rollback()
            raise _error(409, ERROR_DUPLICATE_URL, "このフィードは既に登録されています") from None
        except httpx.HTTPError as exc:
            session.rollback()
            raise _fetch_failed(exc) from exc
        except FeedParseError as exc:
            session.rollback()
            raise _error(422, ERROR_NOT_A_FEED, describe_error(exc)) from exc
        _wake_ai_runner(request)
    if "name" in sent:
        feed.name = (body.name or "").strip()
    if "fetch_interval_minutes" in sent:
        feed.fetch_interval_minutes = body.fetch_interval_minutes
    if "enabled" in sent and body.enabled is not None:
        feed.enabled = body.enabled
    if "group_id" in sent:
        feed.group_id = body.group_id
    session.commit()
    return _feed_out(session, feed)


@router.delete("/{feed_id}", status_code=204)
def delete_feed(feed_id: int, session: SessionDep) -> None:
    # 関連記事は ON DELETE CASCADE で削除される。確認はGUI側で行う
    session.delete(_get_feed(session, feed_id))
    session.commit()


@router.post("/{feed_id}/fetch", response_model=FetchOut)
def fetch_now(feed_id: int, request: Request, session: SessionDep, client: ClientDep) -> FetchOut:
    """有効/無効にかかわらず今すぐ1回取得する。失敗は例外にせず last_fetch_* に反映する。"""
    feed = _get_feed(session, feed_id)
    added = fetch_and_store(
        session,
        feed,
        client=client,
        translation=get_settings().translation,
        recommend=get_settings().recommend,
    )
    _wake_ai_runner(request)
    return FetchOut(added=added, feed=_feed_out(session, feed))
