"""おすすめ（記事のスコア）のAPI。一覧・状態・再計算の投入。"""

from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deep_tracker.api.articles import (
    SORT_KEY,
    ArticleSummary,
    FilterDep,
    summary_fields,
)
from deep_tracker.api.deps import get_session
from deep_tracker.config import get_settings
from deep_tracker.db import AiJob, Article, ArticleRecommendation, Feed
from deep_tracker.jobs.ai_jobs import STATUS_FAILED, STATUS_PENDING, STATUS_RUNNING
from deep_tracker.recommend import (
    JOB_KIND,
    RESCORE_FLAG,
    RecommendDisabled,
    RescoreAlreadyRunning,
    current_context_hash,
    enqueue_rescore,
    stale_score_count,
)

router = APIRouter(prefix="/recommendations", tags=["recommendations"])

SessionDep = Annotated[Session, Depends(get_session)]

ERROR_DISABLED = "recommend_disabled"
ERROR_NO_INTEREST = "no_interest"
ERROR_RESCORE_RUNNING = "rescore_running"

# 同じ再計算で投入された複数バッチのジョブは、この間隔内に作られる
_RESCORE_RUN_WINDOW = timedelta(minutes=1)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


class RecommendedArticle(ArticleSummary):
    score: int
    reason: str
    scored_at: datetime
    # 採点後に興味情報・フィードバックが変わった（古い）スコアか
    stale: bool


class RecommendationList(BaseModel):
    items: list[RecommendedArticle]
    total: int
    limit: int
    offset: int


class RecommendationStatus(BaseModel):
    last_scored_at: datetime | None
    scored_count: int
    stale_count: int
    # none: 再計算なし / pending・running: 実行中 / failed: 直近の再計算に失敗したジョブがある
    rescore_status: Literal["none", "pending", "running", "failed"]
    # 興味情報またはフィードバックがあるか。false なら採点できない
    has_interest: bool
    enabled: bool
    min_score: int


class RescoreResult(BaseModel):
    job_ids: list[int]


@router.get("", response_model=RecommendationList)
def list_recommendations(
    session: SessionDep,
    flt: FilterDep,
    min_score: Annotated[
        int | None, Query(ge=0, le=100, description="既定は設定 recommend.min_score")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RecommendationList:
    """スコアの高い順（同点は公開日時の新しい順）。"""
    if min_score is None:
        min_score = get_settings().recommend.min_score
    conds = [*flt.conditions(), ArticleRecommendation.score >= min_score]
    total = (
        session.scalar(
            select(func.count())
            .select_from(Article)
            .join(ArticleRecommendation, ArticleRecommendation.article_id == Article.id)
            .where(*conds)
        )
        or 0
    )
    rows = session.execute(
        select(Article, Feed.name, ArticleRecommendation)
        .join(Feed, Feed.id == Article.feed_id)
        .join(ArticleRecommendation, ArticleRecommendation.article_id == Article.id)
        .where(*conds)
        .order_by(ArticleRecommendation.score.desc(), SORT_KEY.desc(), Article.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    current_hash = current_context_hash(session) if rows else None
    items = [
        RecommendedArticle(
            **summary_fields(a, feed_name),
            score=rec.score,
            reason=rec.reason,
            scored_at=rec.scored_at,
            stale=current_hash is not None and rec.context_hash != current_hash,
        )
        for a, feed_name, rec in rows
    ]
    return RecommendationList(items=items, total=total, limit=limit, offset=offset)


def _rescore_status(session: Session) -> str:
    jobs = [
        j
        for j in session.scalars(
            select(AiJob).where(AiJob.kind == JOB_KIND).order_by(AiJob.id.desc())
        )
        if isinstance(j.input, dict) and j.input.get(RESCORE_FLAG)
    ]
    if not jobs:
        return "none"
    if any(j.status == STATUS_RUNNING for j in jobs):
        return "running"
    if any(j.status == STATUS_PENDING for j in jobs):
        return "pending"
    # 実行中でなければ、直近の再計算（同時に投入されたジョブ群）に失敗がないかを見る
    latest_run = [j for j in jobs if j.created_at >= jobs[0].created_at - _RESCORE_RUN_WINDOW]
    if any(j.status == STATUS_FAILED for j in latest_run):
        return "failed"
    return "none"


@router.get("/status", response_model=RecommendationStatus)
def get_status(session: SessionDep) -> RecommendationStatus:
    settings = get_settings().recommend
    return RecommendationStatus(
        last_scored_at=session.scalar(select(func.max(ArticleRecommendation.scored_at))),
        scored_count=session.scalar(select(func.count()).select_from(ArticleRecommendation)) or 0,
        stale_count=stale_score_count(session),
        rescore_status=_rescore_status(session),  # type: ignore[arg-type]
        has_interest=current_context_hash(session) is not None,
        enabled=settings.enabled,
        min_score=settings.min_score,
    )


@router.post("/rescore", response_model=RescoreResult, status_code=202)
def rescore(request: Request, session: SessionDep) -> RescoreResult:
    """対象期間の全記事の再計算ジョブを投入する。

    エラー: 400 `recommend_disabled`（設定で無効）、400 `no_interest`（興味情報もフィードバックも
    無い）、409 `rescore_running`（再計算が待機中・実行中）。
    """
    settings = get_settings().recommend
    if not settings.enabled:
        raise _error(400, ERROR_DISABLED, "おすすめが無効です（recommend.enabled）")
    if current_context_hash(session) is None:
        raise _error(400, ERROR_NO_INTEREST, "興味情報がありません。興味情報を登録してください")
    try:
        jobs = enqueue_rescore(session, settings)
    except RecommendDisabled as e:
        raise _error(400, ERROR_DISABLED, str(e)) from e
    except RescoreAlreadyRunning as e:
        raise _error(409, ERROR_RESCORE_RUNNING, str(e)) from e
    runner = getattr(request.app.state, "ai_runner", None)
    if runner is not None:
        runner.notify()
    return RescoreResult(job_ids=[j.id for j in jobs])
