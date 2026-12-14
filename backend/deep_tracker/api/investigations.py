"""調査指示（記事をきっかけにした調査依頼issueの案の作成）。

案の作成はAIジョブキューを使わず、リクエストの中で完了まで待つ。同時に実行できるのは1件。
クライアントの切断または cancel API で中断できる。
"""

import asyncio
import logging
import subprocess
from datetime import datetime
from typing import Annotated

from anyio import to_thread
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from deep_tracker.ai import AIProvider
from deep_tracker.api.deps import get_ai_provider, get_session
from deep_tracker.config import get_settings
from deep_tracker.db import Article, Investigation, make_session_factory
from deep_tracker.db.models import utcnow
from deep_tracker.investigation import (
    STATUS_CANCELLED,
    STATUS_CREATED,
    STATUS_CREATING,
    STATUS_DRAFTED,
    STATUS_DRAFTING,
    STATUS_FAILED,
)
from deep_tracker.investigation.draft import ActiveDraft, draft_issue, registry
from deep_tracker.investigation.github import GitHubIssueError, Runner, create_issue
from deep_tracker.jobs.ai_jobs import RATE_LIMIT_ERROR_PREFIX

logger = logging.getLogger("deep_tracker.investigation")

router = APIRouter(tags=["investigations"])

SessionDep = Annotated[Session, Depends(get_session)]
ProviderDep = Annotated[AIProvider, Depends(get_ai_provider)]

MAX_INSTRUCTION_CHARS = 4000
MAX_ISSUE_TITLE_CHARS = 256
# GitHub の本文上限（65536）に、末尾の出典行の分の余裕を持たせる
MAX_ISSUE_BODY_CHARS = 60000
# 切断の確認間隔（秒）
DISCONNECT_POLL_SECONDS = 0.5
# cancel API が、中断の完了を待つ最大秒数
CANCEL_WAIT_SECONDS = 30


class InvestigationIn(BaseModel):
    instruction: str = Field(max_length=MAX_INSTRUCTION_CHARS)

    @field_validator("instruction")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("調査内容を入力してください")
        return v


class ApproveIn(BaseModel):
    title: str = Field(max_length=MAX_ISSUE_TITLE_CHARS * 4)
    body: str = Field(max_length=MAX_ISSUE_BODY_CHARS)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("タイトルを入力してください")
        if len(v) > MAX_ISSUE_TITLE_CHARS:
            raise ValueError(f"タイトルは{MAX_ISSUE_TITLE_CHARS}文字以内にしてください")
        return v

    @field_validator("body")
    @classmethod
    def _body(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("本文を入力してください")
        return v


def get_gh_runner() -> Runner:
    """gh の実行関数。テストで差し替える。"""
    return subprocess.run


GhRunnerDep = Annotated[Runner, Depends(get_gh_runner)]


class InvestigationOut(BaseModel):
    id: int
    article_id: int
    instruction: str
    status: str
    draft_title: str | None
    draft_body: str | None
    issue_number: int | None
    issue_url: str | None
    error: str | None
    # 利用制限で失敗した（他のAIジョブと同じ再試行表示にする）
    rate_limited: bool
    created_at: datetime
    updated_at: datetime


def to_out(inv: Investigation) -> InvestigationOut:
    return InvestigationOut(
        id=inv.id,
        article_id=inv.article_id,
        instruction=inv.instruction,
        status=inv.status,
        draft_title=inv.draft_title,
        draft_body=inv.draft_body,
        issue_number=inv.issue_number,
        issue_url=inv.issue_url,
        error=inv.error,
        rate_limited=inv.status == STATUS_FAILED
        and (inv.error or "").startswith(RATE_LIMIT_ERROR_PREFIX),
        created_at=inv.created_at,
        updated_at=inv.updated_at,
    )


def _get(session: Session, investigation_id: int) -> Investigation:
    inv = session.get(Investigation, investigation_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="調査指示が見つかりません")
    return inv


def _create_row(session: Session, article_id: int, instruction: str) -> int:
    if session.get(Article, article_id) is None:
        raise HTTPException(status_code=404, detail="記事が見つかりません")
    inv = Investigation(article_id=article_id, instruction=instruction, status=STATUS_DRAFTING)
    session.add(inv)
    session.commit()
    return inv.id


def _run_draft(bind, provider: AIProvider, investigation_id: int, entry: ActiveDraft) -> None:
    """ワーカースレッドで案を作る。リクエストのセッションとは別のセッションを使う。

    実行枠はスレッドの終了時（AIのプロセスが残らなくなってから）に解放する。
    """
    factory = make_session_factory(bind)
    try:
        try:
            with factory() as session:
                inv = session.get(Investigation, investigation_id)
                if inv is not None:
                    draft_issue(session, provider, inv, entry.cancel_event)
        except Exception as e:  # noqa: BLE001 - DB書き込みの失敗などで drafting のまま残さない
            logger.exception("調査issueの案の保存に失敗しました (id=%s)", investigation_id)
            with factory() as session:
                session.execute(
                    update(Investigation)
                    .where(Investigation.id == investigation_id)
                    .values(
                        status=STATUS_FAILED, error=f"{type(e).__name__}: {e}", updated_at=utcnow()
                    )
                )
                session.commit()
    finally:
        registry.release(entry)


@router.post("/articles/{article_id}/investigations", response_model=InvestigationOut)
async def create_investigation(
    article_id: int,
    body: InvestigationIn,
    request: Request,
    session: SessionDep,
    provider: ProviderDep,
) -> InvestigationOut:
    """調査指示を作り、AIがissueの案を作り終えるまで待って結果を返す。"""
    if not get_settings().investigation.enabled:
        raise HTTPException(status_code=409, detail="調査指示は無効です（設定 investigation）")
    entry = registry.acquire()
    if entry is None:
        raise HTTPException(
            status_code=409, detail="別の調査指示の計画を作成中です。完了してから実行してください"
        )
    started = False
    try:
        investigation_id = await run_in_threadpool(
            _create_row, session, article_id, body.instruction
        )
        entry.investigation_id = investigation_id
        task = asyncio.ensure_future(
            to_thread.run_sync(_run_draft, session.get_bind(), provider, investigation_id, entry)
        )
        started = True
        while True:
            done, _ = await asyncio.wait({task}, timeout=DISCONNECT_POLL_SECONDS)
            if done:
                break
            if not entry.cancel_event.is_set() and await request.is_disconnected():
                entry.cancel_event.set()
        task.result()
    except BaseException:
        # サーバー終了などでハンドラが中断されたら、AIの実行も止める
        entry.cancel_event.set()
        raise
    finally:
        if not started:
            registry.release(entry)

    def _load() -> InvestigationOut:
        session.expire_all()
        return to_out(_get(session, investigation_id))

    return await run_in_threadpool(_load)


@router.post("/investigations/{investigation_id}/cancel", response_model=InvestigationOut)
def cancel_investigation(investigation_id: int, session: SessionDep) -> InvestigationOut:
    """計画作成中の調査指示を中断する。中断の完了（cancelled になる）まで待って返す。"""
    inv = _get(session, investigation_id)
    entry = registry.find(investigation_id)
    if inv.status != STATUS_DRAFTING or entry is None:
        raise HTTPException(status_code=409, detail="計画を作成中ではありません")
    entry.cancel_event.set()
    if not entry.done_event.wait(CANCEL_WAIT_SECONDS):
        raise HTTPException(status_code=504, detail="中断の完了を確認できませんでした")
    session.expire_all()
    return to_out(_get(session, investigation_id))


@router.post("/investigations/{investigation_id}/approve", response_model=InvestigationOut)
def approve_investigation(
    investigation_id: int, body: ApproveIn, session: SessionDep, runner: GhRunnerDep
) -> InvestigationOut:
    """案（ユーザーが修正した内容）で、調査先リポジトリにissueを作成する。"""
    settings = get_settings().investigation
    if not settings.enabled:
        raise HTTPException(status_code=409, detail="調査指示は無効です（設定 investigation）")
    inv = _get(session, investigation_id)
    # 二重作成を防ぐため、gh の実行前に creating へ原子的に遷移する。
    # 承認できるのは drafted と、案が残っていて issue 未作成の failed（再承認）
    claimed = session.execute(
        update(Investigation)
        .where(
            Investigation.id == investigation_id,
            Investigation.issue_url.is_(None),
            (Investigation.status == STATUS_DRAFTED)
            | ((Investigation.status == STATUS_FAILED) & Investigation.draft_title.is_not(None)),
        )
        .values(
            status=STATUS_CREATING,
            draft_title=body.title,
            draft_body=body.body,
            error=None,
            updated_at=utcnow(),
        )
    )
    session.commit()
    if claimed.rowcount != 1:
        raise HTTPException(status_code=409, detail="承認できる状態ではありません")
    session.refresh(inv)

    article = session.get(Article, inv.article_id)
    issue_body = body.body
    if article is not None:
        issue_body += f"\n\n---\nDeep Tracker の記事から作成: {article.url}"
    try:
        ref = create_issue(settings, body.title, issue_body, runner)
    except GitHubIssueError as e:
        inv.status = STATUS_FAILED
        inv.error = str(e)
    except Exception as e:  # noqa: BLE001 - creating のまま残さない
        logger.exception("調査issueの作成で予期しないエラー (id=%s)", investigation_id)
        inv.status = STATUS_FAILED
        inv.error = f"{type(e).__name__}: {e}"
    else:
        inv.status = STATUS_CREATED
        inv.issue_number = ref.number
        inv.issue_url = ref.url
        inv.error = None
    inv.updated_at = utcnow()
    session.commit()
    return to_out(inv)


@router.get("/articles/{article_id}/investigations", response_model=list[InvestigationOut])
def list_investigations(article_id: int, session: SessionDep) -> list[InvestigationOut]:
    if session.get(Article, article_id) is None:
        raise HTTPException(status_code=404, detail="記事が見つかりません")
    rows = session.scalars(
        select(Investigation)
        .where(Investigation.article_id == article_id)
        .order_by(Investigation.id.desc())
    )
    return [to_out(r) for r in rows]


@router.get("/investigations/{investigation_id}", response_model=InvestigationOut)
def get_investigation(investigation_id: int, session: SessionDep) -> InvestigationOut:
    return to_out(_get(session, investigation_id))


@router.delete("/investigations/{investigation_id}", status_code=204)
def delete_investigation(investigation_id: int, session: SessionDep) -> None:
    """案の破棄・失敗・キャンセルした調査指示の整理。作成済み・実行中のものは削除できない。"""
    inv = _get(session, investigation_id)
    if inv.status not in (STATUS_DRAFTED, STATUS_FAILED, STATUS_CANCELLED):
        raise HTTPException(status_code=409, detail="作成済み・実行中の調査指示は削除できません")
    session.delete(inv)
    session.commit()
