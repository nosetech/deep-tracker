"""調査指示と記事から、調査依頼issueの案（タイトル・本文）をAIに作らせる。

AIジョブキュー（`ai_jobs`）は使わず、呼び出し元が完了まで待つ同期処理。
同時に実行できるのは1件（Claude Code の利用枠を守るため）。
"""

import json
import logging
import threading
from dataclasses import dataclass, field
from importlib import resources

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from deep_tracker.ai import AICancelledError, AIError, AIProvider, RateLimitError
from deep_tracker.ai.output import strip_code_fence
from deep_tracker.db import Article, Feed, Investigation
from deep_tracker.db.models import utcnow
from deep_tracker.investigation import (
    STATUS_CANCELLED,
    STATUS_DRAFTED,
    STATUS_FAILED,
)
from deep_tracker.jobs.ai_jobs import RATE_LIMIT_ERROR_PREFIX
from deep_tracker.translate.detect import strip_html

logger = logging.getLogger("deep_tracker.investigation")

# プロンプトに含める記事本文の最大文字数（HTML除去・空白をまとめた先頭。サマリと同方針）
MAX_EXCERPT_CHARS = 3000
MAX_TITLE_CHARS = 256
CANCELLED_ERROR = "キャンセルしました"


class InvalidInvestigationOutput(AIError):
    """AIの出力が期待する構造になっていない。"""


class _DraftOutput(BaseModel):
    title: str
    body: str


def load_prompt() -> str:
    return (
        resources.files("deep_tracker.investigation")
        .joinpath("prompts/draft.md")
        .read_text("utf-8")
    )


def parse_draft_output(text: str) -> tuple[str, str]:
    """AIの出力を検証し、(タイトル, 本文) を返す。不正なら InvalidInvestigationOutput。"""
    try:
        output = _DraftOutput.model_validate_json(strip_code_fence(text))
    except ValidationError as e:
        raise InvalidInvestigationOutput(
            f"issue案の出力が不正です: {e.error_count()} 件の検証エラー"
        ) from e
    title = " ".join(output.title.split())
    body = output.body.strip()
    if not title:
        raise InvalidInvestigationOutput("issue案の出力が不正です: タイトルが空です")
    if len(title) > MAX_TITLE_CHARS:
        raise InvalidInvestigationOutput(
            f"issue案の出力が不正です: タイトルが{MAX_TITLE_CHARS}文字を超えています"
        )
    if not body:
        raise InvalidInvestigationOutput("issue案の出力が不正です: 本文が空です")
    return title, body


def build_input(session: Session, investigation: Investigation) -> str:
    article = session.get(Article, investigation.article_id)
    if article is None:
        raise AIError("記事が見つかりません")
    feed = session.get(Feed, article.feed_id)
    excerpt = " ".join(strip_html(article.content_ja or article.content or "").split())
    payload = {
        "article": {
            "title": article.title_ja or article.title,
            "url": article.url,
            "feed": feed.name if feed else None,
            "published_at": article.published_at.isoformat() if article.published_at else None,
            "excerpt": excerpt[:MAX_EXCERPT_CHARS],
        },
        "instruction": investigation.instruction,
    }
    return json.dumps(payload, ensure_ascii=False)


def _failure_message(e: Exception) -> str:
    if isinstance(e, RateLimitError):
        message = f"{RATE_LIMIT_ERROR_PREFIX}: {e}"
        if e.reset_text:
            message += f"（解除予定: {e.reset_text}）"
        return message
    if isinstance(e, AIError):
        return str(e) or type(e).__name__
    return f"{type(e).__name__}: {e}"


def draft_issue(
    session: Session,
    provider: AIProvider,
    investigation: Investigation,
    cancel_event: threading.Event | None = None,
) -> Investigation:
    """issueの案を作って保存し、結果の行を返す。AIの失敗では例外を送出せず status に反映する。

    成功は drafted（draft_title / draft_body）、失敗は failed（error）、キャンセルは cancelled。
    """
    try:
        result = provider.generate(
            load_prompt(),
            input_text=build_input(session, investigation),
            cancel_event=cancel_event,
        )
        if cancel_event is not None and cancel_event.is_set():
            raise AICancelledError()
        title, body = parse_draft_output(result.text)
    except AICancelledError:
        investigation.status = STATUS_CANCELLED
        investigation.error = CANCELLED_ERROR
    except Exception as e:  # noqa: BLE001 - 予期しない例外も失敗として記録する
        if not isinstance(e, AIError):
            logger.exception("調査issueの案の作成で予期しないエラー (id=%s)", investigation.id)
        investigation.status = STATUS_FAILED
        investigation.error = _failure_message(e)
    else:
        investigation.status = STATUS_DRAFTED
        investigation.draft_title = title
        investigation.draft_body = body
        investigation.error = None
    investigation.updated_at = utcnow()
    session.commit()
    return investigation


@dataclass
class ActiveDraft:
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    investigation_id: int | None = None


class DraftRegistry:
    """実行中の案の作成を1件に限り管理する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: ActiveDraft | None = None

    def acquire(self) -> ActiveDraft | None:
        """実行枠を取る。すでに実行中なら None。"""
        with self._lock:
            if self._active is not None:
                return None
            self._active = ActiveDraft()
            return self._active

    def release(self, entry: ActiveDraft) -> None:
        with self._lock:
            if self._active is entry:
                self._active = None
        entry.done_event.set()

    def find(self, investigation_id: int) -> ActiveDraft | None:
        with self._lock:
            active = self._active
            if active is not None and active.investigation_id == investigation_id:
                return active
            return None


registry = DraftRegistry()
