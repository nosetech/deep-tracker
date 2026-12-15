"""おすすめ（記事のスコア）のAPI。一覧・状態・再計算の投入。"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from deep_tracker.api.articles import (
    SORT_KEY,
    ArticleFilter,
    ArticleNeighbor,
    ArticleSummary,
    FilterDep,
    investigation_info,
    summary_fields,
)
from deep_tracker.api.deps import get_session
from deep_tracker.config import get_settings
from deep_tracker.db import AiJob, Article, ArticleRecommendation, Feed
from deep_tracker.db.models import utcnow
from deep_tracker.jobs.ai_jobs import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RUNNING,
    is_rate_limited,
)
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
# 利用制限の失敗理由の末尾に付く解除予定（jobs.ai_jobs._failure_message）
_RESET_RE = re.compile(r"（解除予定: (.+)）$")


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


class RecommendationUnreadCount(BaseModel):
    total: int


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
    # 採点の対象期間（直近N日に公開された記事）
    window_days: int
    # 直近の再計算のジョブID（同時に投入したジョブ群の最大ID）。画面で失敗表示を閉じた記録に使う
    rescore_job_id: int | None = None
    # 直近の再計算で採点の対象にした記事数
    rescore_article_count: int | None = None
    # rescore_status が failed のときの失敗理由
    rescore_error: str | None = None
    rescore_rate_limited: bool = False
    # 利用制限の解除予定（CLIの出力から取れた場合）
    rescore_reset_text: str | None = None


class RecommendationNeighbors(BaseModel):
    """おすすめの並び順（スコアの高い順）での前後の記事。"""

    higher: ArticleNeighbor | None
    lower: ArticleNeighbor | None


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
    counts, issues = investigation_info(session, [a.id for a, _, _ in rows])
    items = [
        RecommendedArticle(
            **summary_fields(a, feed_name),
            investigation_count=counts.get(a.id, 0),
            investigation_issues=issues.get(a.id, []),
            score=rec.score,
            reason=rec.reason,
            scored_at=rec.scored_at,
            stale=current_hash is not None and rec.context_hash != current_hash,
        )
        for a, feed_name, rec in rows
    ]
    return RecommendationList(items=items, total=total, limit=limit, offset=offset)


@dataclass
class _RescoreState:
    status: str = "none"
    job_id: int | None = None
    article_count: int | None = None
    error: str | None = None
    rate_limited: bool = False
    reset_text: str | None = None


def _rescore_state(session: Session) -> _RescoreState:
    jobs = [
        j
        for j in session.scalars(
            select(AiJob).where(AiJob.kind == JOB_KIND).order_by(AiJob.id.desc())
        )
        if isinstance(j.input, dict) and j.input.get(RESCORE_FLAG)
    ]
    if not jobs:
        return _RescoreState()
    # 直近の再計算（同時に投入されたジョブ群）
    latest_run = [j for j in jobs if j.created_at >= jobs[0].created_at - _RESCORE_RUN_WINDOW]
    count = sum(len(j.input.get("article_ids") or []) for j in latest_run)
    if any(j.status == STATUS_RUNNING for j in jobs):
        return _RescoreState("running", jobs[0].id, count)
    if any(j.status == STATUS_PENDING for j in jobs):
        return _RescoreState("pending", jobs[0].id, count)
    # 実行中でなければ、直近の再計算に失敗がないかを見る
    failed = [j for j in latest_run if j.status == STATUS_FAILED]
    if not failed:
        return _RescoreState("none", jobs[0].id, count)
    # 利用制限の失敗を優先して示す（解除後に再試行すればよいことが分かるため）
    job = next((j for j in failed if is_rate_limited(j)), failed[0])
    match = _RESET_RE.search(job.error or "")
    return _RescoreState(
        "failed",
        jobs[0].id,
        count,
        error=job.error,
        rate_limited=is_rate_limited(job),
        reset_text=match.group(1) if match else None,
    )


@router.get("/status", response_model=RecommendationStatus)
def get_status(session: SessionDep) -> RecommendationStatus:
    settings = get_settings().recommend
    rescore = _rescore_state(session)
    return RecommendationStatus(
        last_scored_at=session.scalar(select(func.max(ArticleRecommendation.scored_at))),
        scored_count=session.scalar(select(func.count()).select_from(ArticleRecommendation)) or 0,
        stale_count=stale_score_count(session),
        rescore_status=rescore.status,  # type: ignore[arg-type]
        has_interest=current_context_hash(session) is not None,
        enabled=settings.enabled,
        min_score=settings.min_score,
        window_days=settings.window_days,
        rescore_job_id=rescore.job_id,
        rescore_article_count=rescore.article_count,
        rescore_error=rescore.error,
        rescore_rate_limited=rescore.rate_limited,
        rescore_reset_text=rescore.reset_text,
    )


@router.get("/unread-count", response_model=RecommendationUnreadCount)
def get_unread_count(session: SessionDep) -> RecommendationUnreadCount:
    """未読のおすすめ記事の件数（ナビのバッジ用）。

    条件は、絞り込みを既定にしたおすすめ一覧の未読件数と同じ（下限 `recommend.min_score` 以上、
    直近 `recommend.window_days` 日。古いスコアも数える）。おすすめが無効の場合と、興味情報も
    フィードバックも無い場合は、一覧が出ないので0件。
    """
    settings = get_settings().recommend
    if not settings.enabled or current_context_hash(session) is None:
        return RecommendationUnreadCount(total=0)
    flt = ArticleFilter(
        unread_only=True,
        since=utcnow() - timedelta(days=settings.window_days),
        # Query() の既定値を持つ引数は、直接呼ぶ場合は明示する
        group_id=None,
        until=None,
        q=None,
    )
    total = session.scalar(
        select(func.count())
        .select_from(Article)
        .join(ArticleRecommendation, ArticleRecommendation.article_id == Article.id)
        .where(*flt.conditions(), ArticleRecommendation.score >= settings.min_score)
    )
    return RecommendationUnreadCount(total=total or 0)


@router.get("/{article_id}/neighbors", response_model=RecommendationNeighbors)
def get_neighbors(
    article_id: int,
    session: SessionDep,
    flt: FilterDep,
    min_score: Annotated[
        int | None, Query(ge=0, le=100, description="既定は設定 recommend.min_score")
    ] = None,
) -> RecommendationNeighbors:
    """おすすめ一覧（同じ絞り込み条件）の並び順での前後の記事。記事に採点が無ければ両方 None。"""
    if min_score is None:
        min_score = get_settings().recommend.min_score
    row = session.execute(
        select(ArticleRecommendation.score, SORT_KEY)
        .select_from(Article)
        .join(ArticleRecommendation, ArticleRecommendation.article_id == Article.id)
        .where(Article.id == article_id)
    ).first()
    if row is None:
        if session.get(Article, article_id) is None:
            raise HTTPException(status_code=404, detail="記事が見つかりません")
        return RecommendationNeighbors(higher=None, lower=None)
    score, key = row
    conds = [*flt.conditions(), ArticleRecommendation.score >= min_score]
    score_col = ArticleRecommendation.score

    def neighbor(higher: bool) -> ArticleNeighbor | None:
        # 一覧は (score desc, SORT_KEY desc, id desc)。higher はその1つ前
        if higher:
            pos = or_(
                score_col > score,
                and_(score_col == score, SORT_KEY > key),
                and_(score_col == score, SORT_KEY == key, Article.id > article_id),
            )
            order = (score_col.asc(), SORT_KEY.asc(), Article.id.asc())
        else:
            pos = or_(
                score_col < score,
                and_(score_col == score, SORT_KEY < key),
                and_(score_col == score, SORT_KEY == key, Article.id < article_id),
            )
            order = (score_col.desc(), SORT_KEY.desc(), Article.id.desc())
        found = session.execute(
            select(Article.id, func.coalesce(Article.title_ja, Article.title))
            .join(ArticleRecommendation, ArticleRecommendation.article_id == Article.id)
            .where(pos, *conds)
            .order_by(*order)
            .limit(1)
        ).first()
        return ArticleNeighbor(id=found[0], title=found[1]) if found else None

    return RecommendationNeighbors(higher=neighbor(True), lower=neighbor(False))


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
