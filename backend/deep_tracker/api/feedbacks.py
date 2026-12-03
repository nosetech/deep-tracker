"""記事への「興味あり/なし」のフィードバックと、その履歴。

記事1件につき最新の判定1行を持つ。既読/未読・マークとは独立で、フィードバックしても既読にはならない。
記事が保存期間で削除されても履歴は残り（article_id が NULL になる）、スナップショットで表示する。
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deep_tracker.api.deps import get_session
from deep_tracker.db import Article, ArticleFeedback, Feed
from deep_tracker.db.models import utcnow

router = APIRouter(tags=["feedbacks"])

SessionDep = Annotated[Session, Depends(get_session)]

FeedbackValue = Literal["interested", "not_interested"]

ERROR_NOT_FOUND = "feedback_not_found"
ERROR_ALREADY_EXISTS = "feedback_exists"


class Feedback(BaseModel):
    """記事の現在のフィードバック（記事詳細・PUT の応答に含める）。"""

    id: int
    value: FeedbackValue
    created_at: datetime
    # 判定日時
    updated_at: datetime


class FeedbackState(BaseModel):
    # 記事ID
    id: int
    # 未設定（取り消し後を含む）は None
    feedback: Feedback | None


class FeedbackUpdate(BaseModel):
    # None で取り消し
    value: FeedbackValue | None


class FeedbackItem(BaseModel):
    """フィードバック履歴の1件。"""

    id: int
    # 記事が保存期間などで削除済みなら None
    article_id: int | None
    value: FeedbackValue
    created_at: datetime
    updated_at: datetime
    # 以下はフィードバック時点のスナップショット（記事が残っていて翻訳済みなら、最新の日本語訳）
    article_title: str
    article_title_ja: str | None
    article_url: str | None
    feed_name: str


class FeedbackCounts(BaseModel):
    all: int
    interested: int
    not_interested: int


class FeedbackList(BaseModel):
    items: list[FeedbackItem]
    # 絞り込み後の件数
    total: int
    page: int
    per_page: int
    # 絞り込み前の判定別の件数
    counts: FeedbackCounts


class FeedbackRestore(BaseModel):
    """履歴からの取り消しを元に戻す。DELETE /feedbacks/{id} の応答をそのまま渡す。"""

    article_id: int | None
    value: FeedbackValue
    created_at: AwareDatetime
    updated_at: AwareDatetime
    article_title: str = Field(max_length=100_000)
    article_title_ja: str | None = Field(default=None, max_length=100_000)
    article_url: str | None = Field(default=None, max_length=2048)
    feed_name: str = Field(max_length=255)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def current_feedback(session: Session, article_id: int) -> Feedback | None:
    fb = session.scalar(select(ArticleFeedback).where(ArticleFeedback.article_id == article_id))
    return None if fb is None else Feedback.model_validate(fb, from_attributes=True)


def _item(fb: ArticleFeedback, live_title_ja: str | None = None) -> FeedbackItem:
    item = FeedbackItem.model_validate(fb, from_attributes=True)
    if live_title_ja:
        item.article_title_ja = live_title_ja
    return item


@router.put("/articles/{article_id}/feedback", response_model=FeedbackState)
def set_feedback(article_id: int, body: FeedbackUpdate, session: SessionDep) -> FeedbackState:
    """記事のフィードバックを設定する。反対の判定は更新、null は取り消し（行を削除）。

    同じ判定の再指定では判定日時を変えない（スナップショットのみ最新の記事の内容にそろえる）。
    """
    article = session.get(Article, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="記事が見つかりません")
    fb = session.scalar(select(ArticleFeedback).where(ArticleFeedback.article_id == article.id))
    if body.value is None:
        if fb is not None:
            session.delete(fb)
            session.commit()
        return FeedbackState(id=article.id, feedback=None)
    feed = session.get(Feed, article.feed_id)
    assert feed is not None
    now = utcnow()
    if fb is None:
        fb = ArticleFeedback(
            article_id=article.id, value=body.value, created_at=now, updated_at=now
        )
        session.add(fb)
    elif fb.value != body.value:
        fb.value = body.value
        fb.updated_at = now
    # スナップショットは最新の記事の内容にそろえる
    fb.article_title = article.title
    fb.article_title_ja = article.title_ja
    fb.article_url = article.url
    fb.feed_name = feed.name
    session.commit()
    return FeedbackState(id=article.id, feedback=Feedback.model_validate(fb, from_attributes=True))


@router.get("/feedbacks", response_model=FeedbackList)
def list_feedbacks(
    session: SessionDep,
    value: FeedbackValue | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 10,
) -> FeedbackList:
    """フィードバック履歴（判定日時の新しい順）。"""
    by_value = dict(
        session.execute(
            select(ArticleFeedback.value, func.count()).group_by(ArticleFeedback.value)
        ).all()
    )
    counts = FeedbackCounts(
        all=sum(by_value.values()),
        interested=by_value.get("interested", 0),
        not_interested=by_value.get("not_interested", 0),
    )
    conds = [] if value is None else [ArticleFeedback.value == value]
    rows = session.execute(
        select(ArticleFeedback, Article.title_ja)
        .outerjoin(Article, Article.id == ArticleFeedback.article_id)
        .where(*conds)
        .order_by(ArticleFeedback.updated_at.desc(), ArticleFeedback.id.desc())
        .limit(per_page)
        .offset((page - 1) * per_page)
    ).all()
    return FeedbackList(
        items=[_item(fb, title_ja) for fb, title_ja in rows],
        total=counts.all if value is None else getattr(counts, value),
        page=page,
        per_page=per_page,
        counts=counts,
    )


@router.delete("/feedbacks/{feedback_id}", response_model=FeedbackItem)
def delete_feedback(feedback_id: int, session: SessionDep) -> FeedbackItem:
    """履歴からの取り消し。削除した履歴を返す（POST /feedbacks に渡すと元に戻せる）。"""
    fb = session.get(ArticleFeedback, feedback_id)
    if fb is None:
        raise _error(404, ERROR_NOT_FOUND, "フィードバックが見つかりません")
    article = None if fb.article_id is None else session.get(Article, fb.article_id)
    item = _item(fb, article.title_ja if article else None)
    session.delete(fb)
    session.commit()
    return item


@router.post("/feedbacks", response_model=FeedbackItem, status_code=201)
def restore_feedback(body: FeedbackRestore, session: SessionDep) -> FeedbackItem:
    """取り消した履歴を元に戻す。記事が削除済みなら記事との関連なし（article_id=None）で戻す。

    その記事に別のフィードバックがすでにある場合は 409。
    """
    article_id = body.article_id
    if article_id is not None and session.get(Article, article_id) is None:
        article_id = None
    if article_id is not None and session.scalar(
        select(ArticleFeedback.id).where(ArticleFeedback.article_id == article_id)
    ):
        raise _error(409, ERROR_ALREADY_EXISTS, "この記事にはすでにフィードバックがあります")
    fb = ArticleFeedback(**body.model_dump(exclude={"article_id"}), article_id=article_id)
    session.add(fb)
    session.commit()
    return _item(fb)
