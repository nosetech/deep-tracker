"""興味コンテキストをもとに、AIで記事ごとの興味スコア（0〜100）を採点して保存する。

結果は `article_recommendations` に記事1件につき1行で保存（upsert）し、採点に使った
興味コンテキストの SHA-256 を `context_hash` に記録する。
"""

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from importlib import resources
from string import Template
from typing import Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from deep_tracker.ai import AIError, AIProvider, RateLimitError
from deep_tracker.ai.output import strip_code_fence
from deep_tracker.config.models import RecommendSettings
from deep_tracker.db import AiJob, Article, ArticleRecommendation
from deep_tracker.db.models import utcnow
from deep_tracker.interest import build_interest_context
from deep_tracker.jobs.ai_jobs import STATUS_PENDING, STATUS_RUNNING, JobHandler, enqueue_job
from deep_tracker.translate.detect import strip_html

logger = logging.getLogger("deep_tracker.recommend")

JOB_KIND = "score_articles"

# 記事1件あたりの抜粋の最大文字数（サマリと同じ方針で、本文は先頭のみ使う）
MAX_EXCERPT_CHARS = 300
# 理由の最大文字数。超えた分は切り詰める
MAX_REASON_CHARS = 500

_WHITESPACE = re.compile(r"\s+")


class InvalidRecommendOutput(AIError):
    """AIの出力が期待する構造になっていない。"""


class ScoringFailed(AIError):
    """一部または全部のバッチの採点に失敗した。成功したバッチの結果は保存済み。"""

    def __init__(self, message: str, scored: int):
        super().__init__(message)
        self.scored = scored


class _ScoreItem(BaseModel):
    id: int
    score: float = Field(allow_inf_nan=False)
    reason: str


_OUTPUT = TypeAdapter(list[_ScoreItem])


def load_prompt_template() -> Template:
    text = resources.files("deep_tracker.recommend").joinpath("prompts/score.md").read_text("utf-8")
    return Template(text)


def build_prompt(interest_context: str) -> str:
    return load_prompt_template().substitute(interest_context=interest_context.strip())


def context_hash(interest_context: str) -> str:
    """興味コンテキストの SHA-256（16進64文字）を返す。"""
    return hashlib.sha256(interest_context.encode("utf-8")).hexdigest()


def _normalize(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def _excerpt(article: Article) -> str:
    return _normalize(strip_html(article.content_ja or article.content or ""))[:MAX_EXCERPT_CHARS]


def article_payload(article: Article) -> dict[str, Any]:
    """プロンプトに渡す記事1件分。タイトルは翻訳済みなら日本語訳、本文はHTMLを除いた先頭のみ。"""
    return {
        "id": article.id,
        "title": _normalize(article.title_ja or article.title or article.url or ""),
        "feed": article.feed.name,
        "excerpt": _excerpt(article),
    }


def _clamp_score(value: float) -> int:
    return max(0, min(100, round(value)))


def parse_score_output(text: str, valid_ids: set[int]) -> dict[int, tuple[int, str]]:
    """AIの出力を検証し、{記事ID: (スコア, 理由)} を返す。

    範囲外のスコアは 0〜100 に丸める。入力に無いIDは無視し、同じIDが重複したら先のものを使う。
    出力が JSON 配列として不正なら InvalidRecommendOutput。
    """
    try:
        items = _OUTPUT.validate_json(strip_code_fence(text))
    except ValidationError as e:
        raise InvalidRecommendOutput(
            f"おすすめの採点の出力が不正です: {e.error_count()} 件の検証エラー"
        ) from e
    scores: dict[int, tuple[int, str]] = {}
    for item in items:
        if item.id not in valid_ids or item.id in scores:
            continue
        reason = _normalize(item.reason)
        if len(reason) > MAX_REASON_CHARS:
            reason = reason[: MAX_REASON_CHARS - 1] + "…"
        scores[item.id] = (_clamp_score(item.score), reason)
    return scores


def _save_scores(session: Session, scores: dict[int, tuple[int, str]], ctx_hash: str) -> None:
    """採点結果を upsert してコミットする（既存のスコアは上書き）。

    同じ記事を複数のジョブが同時に採点しても一意制約違反にならないよう、ON CONFLICT で更新する。
    """
    now = utcnow()
    stmt = sqlite_insert(ArticleRecommendation).values(
        [
            {
                "article_id": article_id,
                "score": score,
                "reason": reason,
                "context_hash": ctx_hash,
                "scored_at": now,
            }
            for article_id, (score, reason) in scores.items()
        ]
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[ArticleRecommendation.article_id],
            set_={
                "score": stmt.excluded.score,
                "reason": stmt.excluded.reason,
                "context_hash": stmt.excluded.context_hash,
                "scored_at": stmt.excluded.scored_at,
            },
        )
    )
    session.commit()


def score_articles(
    session: Session,
    provider: AIProvider,
    articles: Sequence[Article],
    *,
    batch_size: int,
) -> int:
    """記事を現在の興味コンテキストで採点して保存し、保存した件数を返す。

    `batch_size` 件ずつAIを呼び、バッチ単位でコミットする（途中で失敗しても完了分は残る）。
    出力に含まれなかった記事は未採点のまま残す。興味コンテキストが空なら判断材料が無いため
    採点せず 0 を返す。

    失敗したバッチがあれば、残りのバッチを処理した後に ScoringFailed を送出する。
    利用制限（RateLimitError）に達した場合は、残りのバッチを処理せずにそのまま送出する。
    """
    if not articles:
        return 0
    interest_context = build_interest_context(session)
    if not interest_context.strip():
        logger.info("興味情報もフィードバックも無いため、おすすめの採点をしません")
        return 0
    prompt = build_prompt(interest_context)
    ctx_hash = context_hash(interest_context)

    scored = 0
    batches = [articles[i : i + batch_size] for i in range(0, len(articles), batch_size)]
    errors: list[str] = []
    for batch in batches:
        try:
            payload = json.dumps([article_payload(a) for a in batch], ensure_ascii=False)
            result = provider.generate(prompt, input_text=payload)
            scores = parse_score_output(result.text, {a.id for a in batch})
        except RateLimitError:
            raise
        except AIError as e:
            logger.warning("おすすめの採点に失敗しました（記事 %d 件）: %s", len(batch), e)
            errors.append(str(e) or type(e).__name__)
            continue
        if len(scores) < len(batch):
            logger.warning(
                "おすすめの採点で %d 件中 %d 件の結果がありませんでした（未採点のまま残します）",
                len(batch),
                len(batch) - len(scores),
            )
        if scores:
            _save_scores(session, scores, ctx_hash)
            scored += len(scores)

    if errors:
        raise ScoringFailed(
            f"{len(batches)} バッチ中 {len(errors)} バッチの採点に失敗しました"
            f"（{scored} 件は保存済み）: {errors[-1]}",
            scored,
        )
    return scored


def make_score_handler(
    session_factory: sessionmaker[Session], settings: RecommendSettings
) -> JobHandler:
    """AIジョブ（kind=score_articles）のハンドラを返す。入力は {"article_ids": [int, ...]}。

    削除済みの記事は無視する。記事は公開日時の新しい順に採点する。
    """

    def handler(input_data: Any, provider: AIProvider) -> dict[str, Any]:
        article_ids = list(dict.fromkeys(int(i) for i in input_data["article_ids"]))
        with session_factory() as session:
            articles = list(session.scalars(select(Article).where(Article.id.in_(article_ids))))
            articles.sort(key=lambda a: (a.published_at or a.fetched_at, a.id), reverse=True)
            scored = score_articles(session, provider, articles, batch_size=settings.batch_size)
            return {"requested": len(article_ids), "found": len(articles), "scored": scored}

    return handler


# 再計算ジョブの入力に付けるフラグ。実行中の再計算の重複投入を防ぐために使う
RESCORE_FLAG = "rescore"


class RecommendDisabled(Exception):
    """`recommend.enabled` が false のため、採点の投入はできない。"""


class RescoreAlreadyRunning(Exception):
    """待機中・実行中の再計算ジョブがあるため、再計算を重複して投入できない。"""


def current_context_hash(session: Session) -> str | None:
    """現在の興味コンテキストの SHA-256 を返す。興味情報もフィードバックも無ければ None。"""
    interest_context = build_interest_context(session)
    if not interest_context.strip():
        return None
    return context_hash(interest_context)


def _recency():
    return func.coalesce(Article.published_at, Article.fetched_at)


def _window_start(settings: RecommendSettings, now: datetime | None) -> datetime:
    return (now or utcnow()) - timedelta(days=settings.window_days)


def _active_job_inputs(session: Session) -> list[Any]:
    return list(
        session.scalars(
            select(AiJob.input).where(
                AiJob.kind == JOB_KIND, AiJob.status.in_((STATUS_PENDING, STATUS_RUNNING))
            )
        )
    )


def _active_job_article_ids(session: Session) -> set[int]:
    """待機中・実行中の採点ジョブに含まれる記事IDを返す。"""
    ids: set[int] = set()
    for data in _active_job_inputs(session):
        if isinstance(data, dict):
            ids.update(int(i) for i in data.get("article_ids", []))
    return ids


def has_active_rescore(session: Session) -> bool:
    """待機中・実行中の再計算ジョブがあるか。"""
    return any(
        isinstance(data, dict) and data.get(RESCORE_FLAG) for data in _active_job_inputs(session)
    )


def _enqueue_batches(
    session: Session, article_ids: list[int], batch_size: int, *, rescore: bool
) -> list[AiJob]:
    jobs = []
    for i in range(0, len(article_ids), batch_size):
        data: dict[str, Any] = {"article_ids": article_ids[i : i + batch_size]}
        if rescore:
            data[RESCORE_FLAG] = True
        jobs.append(enqueue_job(session, JOB_KIND, data))
    return jobs


def enqueue_new_scoring(
    session: Session, settings: RecommendSettings, *, now: datetime | None = None
) -> int:
    """対象期間内の未採点の記事を新しい順に上限件数まで採点ジョブに投入し、投入した記事数を返す。

    待機中・実行中のジョブに含まれる記事は除く。`enabled` が false、または興味コンテキストが
    空なら何もしない。日本語以外の記事は翻訳の完了を待たず、翻訳済みでなければ原文のまま採点する。
    """
    if not settings.enabled or current_context_hash(session) is None:
        return 0
    stmt = (
        select(Article.id)
        .outerjoin(ArticleRecommendation, ArticleRecommendation.article_id == Article.id)
        .where(ArticleRecommendation.id.is_(None), _recency() >= _window_start(settings, now))
        .order_by(_recency().desc(), Article.id.desc())
    )
    active = _active_job_article_ids(session)
    ids: list[int] = []
    for article_id in session.scalars(stmt):
        if article_id in active:
            continue
        ids.append(article_id)
        if len(ids) >= settings.max_per_fetch:
            break
    _enqueue_batches(session, ids, settings.batch_size, rescore=False)
    if ids:
        logger.info("おすすめの採点ジョブを投入しました（記事 %d 件）", len(ids))
    return len(ids)


def enqueue_rescore(
    session: Session, settings: RecommendSettings, *, now: datetime | None = None
) -> list[AiJob]:
    """対象期間の全記事を採点し直すジョブを `batch_size` 件ずつ投入し、投入したジョブを返す。

    `enabled` が false なら RecommendDisabled、待機中・実行中の再計算があれば
    RescoreAlreadyRunning（APIでは409）。待機中・実行中のジョブに含まれる記事は除く。
    """
    if not settings.enabled:
        raise RecommendDisabled("おすすめが無効です（recommend.enabled）")
    if has_active_rescore(session):
        raise RescoreAlreadyRunning("再計算が実行中です")
    if current_context_hash(session) is None:
        return []
    active = _active_job_article_ids(session)
    stmt = (
        select(Article.id)
        .where(_recency() >= _window_start(settings, now))
        .order_by(_recency().desc(), Article.id.desc())
    )
    ids = [i for i in session.scalars(stmt) if i not in active]
    jobs = _enqueue_batches(session, ids, settings.batch_size, rescore=True)
    logger.info(
        "おすすめの再計算ジョブを投入しました（記事 %d 件・ジョブ %d 件）", len(ids), len(jobs)
    )
    return jobs


def stale_score_count(session: Session) -> int:
    """採点時の `context_hash` が現在と異なる（古い）スコアの件数を返す。

    興味コンテキストが空なら比較対象が無いため 0。
    """
    current = current_context_hash(session)
    if current is None:
        return 0
    return (
        session.scalar(
            select(func.count())
            .select_from(ArticleRecommendation)
            .where(ArticleRecommendation.context_hash != current)
        )
        or 0
    )
