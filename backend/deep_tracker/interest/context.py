"""AIプロンプトに差し込む「興味コンテキスト」を生成する。

学習方式（興味情報とフィードバック履歴をプロンプトに含める）の土台。興味情報の一覧と、
直近の「興味あり/なし」のフィードバック（記事タイトルとフィード名）をテキスト化する。
フィードバックはスナップショット列を使うため、元記事が削除済みの履歴も含まれる。
"""

import re
from importlib import resources
from string import Template

from sqlalchemy import select
from sqlalchemy.orm import Session

from deep_tracker.db import Article, ArticleFeedback, Interest

# プロンプトに含める興味情報の件数の上限（API側の登録上限と同じ）。超えた分は作成順に先頭から使う
MAX_INTERESTS = 50
# 興味情報1件あたりの最大文字数（API側の登録上限と同じ）
MAX_INTEREST_CHARS = 500
# プロンプトに含めるフィードバックの件数の上限。超えた分は新しい順に切り捨てる
MAX_FEEDBACKS = 100
# フィードバックの行の合計文字数の上限。超えた分は新しい順に切り捨てる
MAX_FEEDBACK_CHARS = 8000
# フィードバック1件あたりのタイトル・フィード名の最大文字数
MAX_TITLE_CHARS = 200

_NONE = "（なし）"
_WHITESPACE = re.compile(r"\s+")


def load_template() -> Template:
    text = (
        resources.files("deep_tracker.interest").joinpath("prompts/context.md").read_text("utf-8")
    )
    return Template(text)


def _clip(text: str, limit: int) -> str:
    """改行を含む連続する空白を1つにまとめ、上限を超えたら末尾を「…」にする。"""
    text = _WHITESPACE.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _interest_lines(session: Session) -> list[str]:
    texts = session.scalars(
        select(Interest.text).order_by(Interest.created_at, Interest.id).limit(MAX_INTERESTS)
    )
    return [f"- {_clip(t, MAX_INTEREST_CHARS)}" for t in texts if t.strip()]


def _feedback_lines(session: Session) -> tuple[list[str], list[str]]:
    """新しい順に上限まで取り、(興味あり, 興味なし) の行に分ける。各リストも新しい順。"""
    rows = session.execute(
        select(ArticleFeedback, Article.title_ja)
        .outerjoin(Article, ArticleFeedback.article_id == Article.id)
        .order_by(ArticleFeedback.updated_at.desc(), ArticleFeedback.id.desc())
        .limit(MAX_FEEDBACKS)
    )
    interested: list[str] = []
    not_interested: list[str] = []
    used = 0
    for fb, live_title_ja in rows:
        # 記事が残っていて翻訳済みなら最新の日本語訳、無ければスナップショット。
        # フィードにタイトルが無い記事は URL で代用する。フィード名は判定時点のスナップショット
        title = (
            live_title_ja
            or fb.article_title_ja
            or fb.article_title.strip()
            or fb.article_url
            or "（タイトルなし）"
        )
        line = f"- {_clip(title, MAX_TITLE_CHARS)}（{_clip(fb.feed_name, MAX_TITLE_CHARS)}）"
        used += len(line) + 1
        if used > MAX_FEEDBACK_CHARS:
            break
        (interested if fb.value == "interested" else not_interested).append(line)
    return interested, not_interested


def build_interest_context(session: Session) -> str:
    """興味情報とフィードバック履歴から、プロンプトに差し込む節のテキストを返す。

    興味情報もフィードバックも無い場合は空文字を返す（呼び出し側が節ごと省略できる）。
    """
    interests = _interest_lines(session)
    interested, not_interested = _feedback_lines(session)
    if not interests and not interested and not not_interested:
        return ""
    return (
        load_template()
        .substitute(
            interests="\n".join(interests) or _NONE,
            interested="\n".join(interested) or _NONE,
            not_interested="\n".join(not_interested) or _NONE,
        )
        .strip()
        + "\n"
    )
