"""サマリ作成プロンプトの組み立てと版管理。

プロンプトは「基本部分（ユーザーが編集できる）」＋「出力形式（システムが固定で付与）」＋
「サマリ用グループ別の指示（システムが付与）」から成る。基本部分だけを `summary_prompt_versions`
に版として保存し、履歴が無いときは同梱の `prompts/summary.md` をデフォルトとして使う。
"""

from importlib import resources

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from deep_tracker.db import SummaryPromptVersion

# 基本部分の最大文字数
MAX_BODY_LENGTH = 20_000
# 保持する履歴の最大件数。超えた分は古い版から削除する
MAX_VERSIONS = 100


def _read(name: str) -> str:
    return resources.files("deep_tracker.summary").joinpath(f"prompts/{name}").read_text("utf-8")


def default_body() -> str:
    """同梱のデフォルト（基本部分）。"""
    return _read("summary.md").strip()


def output_format() -> str:
    """システムが固定で付与する出力形式の指示。`parse_summary_output` の検証に合わせてある。"""
    return _read("summary_format.md").strip()


def current_version(session: Session) -> SummaryPromptVersion | None:
    return session.scalar(
        select(SummaryPromptVersion).order_by(SummaryPromptVersion.id.desc()).limit(1)
    )


def current_body(session: Session) -> str:
    version = current_version(session)
    return version.body if version else default_body()


def add_version(session: Session, body: str) -> SummaryPromptVersion:
    """新しい版を追加し、上限を超えた古い版を削除する。"""
    version = SummaryPromptVersion(body=body)
    session.add(version)
    session.flush()
    oldest_kept = session.scalars(
        select(SummaryPromptVersion.id)
        .order_by(SummaryPromptVersion.id.desc())
        .limit(1)
        .offset(MAX_VERSIONS - 1)
    ).first()
    if oldest_kept is not None:
        session.execute(delete(SummaryPromptVersion).where(SummaryPromptVersion.id < oldest_kept))
    session.commit()
    return version


def build_prompt(session: Session, group_name: str | None = None) -> str:
    """AIに渡すプロンプトを返す。グループ名があれば、そのカテゴリに沿った総評にする指示を加える。"""
    prompt = f"{current_body(session).strip()}\n\n{output_format()}"
    if group_name:
        prompt += (
            f"\n\nこのサマリは「{group_name}」カテゴリの記事だけを対象にしています。"
            "総評は、このカテゴリの観点でまとめてください。"
        )
    return prompt
