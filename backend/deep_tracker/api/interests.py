"""興味情報。設定ではなくGUIで管理するユーザーのデータ（設定ファイルでは扱わない）。"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deep_tracker.api.deps import get_session
from deep_tracker.db import Interest
from deep_tracker.db.models import utcnow

router = APIRouter(prefix="/interests", tags=["interests"])

SessionDep = Annotated[Session, Depends(get_session)]

MAX_LENGTH = 500
MAX_COUNT = 50

ERROR_INVALID_TEXT = "invalid_text"
ERROR_TOO_LONG = "text_too_long"
ERROR_DUPLICATE = "duplicate_interest"
ERROR_LIMIT = "interest_limit"
ERROR_NOT_FOUND = "interest_not_found"


class InterestOut(BaseModel):
    id: int
    text: str
    created_at: datetime
    updated_at: datetime


class InterestIn(BaseModel):
    # 文字数の上限は前後の空白を除いてから検証する（ここは極端に大きい入力を弾くだけ）
    text: str = Field(max_length=10_000)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _out(interest: Interest) -> InterestOut:
    return InterestOut.model_validate(interest, from_attributes=True)


def _normalize(text: str) -> str:
    """重複判定用。空白の連続（改行を含む）を1つにまとめ、大文字・小文字（全角を含む）を区別しない。"""
    return " ".join(text.split()).casefold()


def _text(session: Session, body: InterestIn, exclude_id: int | None = None) -> str:
    text = body.text.strip()
    if not text:
        raise _error(422, ERROR_INVALID_TEXT, "興味情報を入力してください。")
    if len(text) > MAX_LENGTH:
        raise _error(
            422,
            ERROR_TOO_LONG,
            f"{MAX_LENGTH}文字以内で入力してください（現在 {len(text)}文字）。",
        )
    # 件数は上限 MAX_COUNT 件のため、読み出して比較する（SQLite の lower() は ASCII のみ）
    key = _normalize(text)
    if any(
        iid != exclude_id and _normalize(other) == key
        for iid, other in session.execute(select(Interest.id, Interest.text))
    ):
        raise _error(409, ERROR_DUPLICATE, "同じ内容の興味情報がすでにあります。")
    return text


def _get(session: Session, interest_id: int) -> Interest:
    interest = session.get(Interest, interest_id)
    if interest is None:
        raise _error(404, ERROR_NOT_FOUND, "興味情報が見つかりません")
    return interest


@router.get("", response_model=list[InterestOut])
def list_interests(session: SessionDep) -> list[InterestOut]:
    """興味情報の一覧（作成順）。"""
    rows = session.scalars(select(Interest).order_by(Interest.created_at, Interest.id))
    return [_out(i) for i in rows]


@router.post("", response_model=InterestOut, status_code=201)
def create_interest(body: InterestIn, session: SessionDep) -> InterestOut:
    text = _text(session, body)
    if (session.scalar(select(func.count()).select_from(Interest)) or 0) >= MAX_COUNT:
        raise _error(
            409,
            ERROR_LIMIT,
            f"登録できる興味情報は{MAX_COUNT}件までです。不要なものを削除してから追加してください。",
        )
    now = utcnow()
    interest = Interest(text=text, created_at=now, updated_at=now)
    session.add(interest)
    session.commit()
    return _out(interest)


@router.patch("/{interest_id}", response_model=InterestOut)
def update_interest(interest_id: int, body: InterestIn, session: SessionDep) -> InterestOut:
    interest = _get(session, interest_id)
    text = _text(session, body, exclude_id=interest.id)
    if text != interest.text:
        interest.text = text
        interest.updated_at = utcnow()
        session.commit()
    return _out(interest)


@router.delete("/{interest_id}", status_code=204)
def delete_interest(interest_id: int, session: SessionDep) -> None:
    session.delete(_get(session, interest_id))
    session.commit()
