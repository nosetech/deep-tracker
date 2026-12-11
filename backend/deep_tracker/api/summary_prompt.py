"""サマリ作成プロンプト（基本部分）の編集と版履歴。

設定ではなくGUIで管理するユーザーのデータとして DB に保存する（設定ファイルでは扱わない）。
出力形式の指示とサマリ用グループ別の指示はシステム側で付与するため、編集の対象外。
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from deep_tracker.api.deps import get_session
from deep_tracker.db import SummaryPromptVersion
from deep_tracker.summary import prompt as prompts

router = APIRouter(prefix="/summary-prompt", tags=["summary-prompt"])

SessionDep = Annotated[Session, Depends(get_session)]

ERROR_EMPTY = "prompt_empty"
ERROR_TOO_LONG = "prompt_too_long"
ERROR_UNCHANGED = "prompt_unchanged"


class PromptOut(BaseModel):
    body: str
    # 履歴が0件で、同梱のデフォルトを使っているとき true
    is_default: bool
    version_id: int | None
    updated_at: datetime | None
    default_body: str
    # システムが固定で付与する出力形式（編集不可。画面で読み取り専用に表示する）
    output_format: str
    max_length: int


class PromptIn(BaseModel):
    body: str


class VersionOut(BaseModel):
    id: int
    body: str
    created_at: datetime


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _out(session: Session) -> PromptOut:
    version = prompts.current_version(session)
    return PromptOut(
        body=version.body if version else prompts.default_body(),
        is_default=version is None,
        version_id=version.id if version else None,
        updated_at=version.created_at if version else None,
        default_body=prompts.default_body(),
        output_format=prompts.output_format(),
        max_length=prompts.MAX_BODY_LENGTH,
    )


@router.get("", response_model=PromptOut)
def get_prompt(session: SessionDep) -> PromptOut:
    """現在のプロンプト（履歴が無ければデフォルト）と、デフォルト・出力形式。"""
    return _out(session)


@router.put("", response_model=PromptOut)
def put_prompt(body: PromptIn, session: SessionDep) -> PromptOut:
    """新しい版として保存する。現在の内容と同一なら追加しない（409）。"""
    text = body.body.strip()
    if not text:
        raise _error(422, ERROR_EMPTY, "プロンプトを入力してください。")
    if len(text) > prompts.MAX_BODY_LENGTH:
        raise _error(
            422,
            ERROR_TOO_LONG,
            f"{prompts.MAX_BODY_LENGTH:,}文字以内で入力してください（現在 {len(text):,}文字）。",
        )
    if text == prompts.current_body(session).strip():
        raise _error(409, ERROR_UNCHANGED, "現在のプロンプトと同じ内容のため、保存しませんでした。")
    prompts.add_version(session, text)
    return _out(session)


@router.get("/versions", response_model=list[VersionOut])
def list_versions(session: SessionDep) -> list[VersionOut]:
    """版の履歴（新しい順）。差分は画面側で、1つ前の版（最古の版はデフォルト）と比べて出す。"""
    rows = session.scalars(select(SummaryPromptVersion).order_by(SummaryPromptVersion.id.desc()))
    return [VersionOut.model_validate(v, from_attributes=True) for v in rows]
