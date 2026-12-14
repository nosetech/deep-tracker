"""承認された案から、調査先リポジトリに GitHub issue を作成する（`gh issue create`）。"""

import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from deep_tracker.config.models import InvestigationSettings

Runner = Callable[..., "subprocess.CompletedProcess[str]"]

# gh の実行時間の上限（秒）
GH_TIMEOUT_SECONDS = 60
_ISSUE_URL_PATTERN = re.compile(r"https://\S+/issues/(\d+)")


class GitHubIssueError(Exception):
    """issueの作成に失敗した。メッセージはそのまま画面に出せる日本語。"""


@dataclass(frozen=True)
class IssueRef:
    number: int
    url: str


def _classify_failure(stderr: str) -> str:
    low = stderr.lower()
    if "gh auth login" in low or "not logged in" in low:
        return "gh が未ログインです。`gh auth login` でログインしてください"
    if "label" in low and ("not found" in low or "could not add" in low):
        return "調査先リポジトリに指定のラベルがありません（ラベルは自動作成しません）"
    if "could not resolve to a repository" in low:
        return "調査先リポジトリが見つからないか、アクセス権がありません"
    return ""


def create_issue(
    settings: InvestigationSettings,
    title: str,
    body: str,
    runner: Runner = subprocess.run,
) -> IssueRef:
    """issueを作り、番号とURLを返す。失敗は GitHubIssueError。

    本文は標準入力で渡す（引数に展開しない）。shell は使わない。
    """
    if settings.repository is None:
        raise GitHubIssueError(
            "調査先リポジトリが設定されていません（設定 investigation.repository）"
        )
    command = settings.github_command
    if runner is subprocess.run and shutil.which(command) is None:
        raise GitHubIssueError(
            f"gh コマンドが見つかりません（{command}）。"
            "設定 investigation.github_command を確認してください"
        )
    args = [command, "issue", "create", "--repo", settings.repository, "--title", title]
    args += ["--body-file", "-"]
    for label in settings.labels:
        args += ["--label", label]
    try:
        proc = runner(
            args,
            input=body,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as e:
        raise GitHubIssueError(f"gh コマンドが見つかりません（{command}）") from e
    except subprocess.TimeoutExpired as e:
        raise GitHubIssueError(
            f"{GH_TIMEOUT_SECONDS}秒でタイムアウトしました。"
            "issueが作成済みか GitHub 上で確認してください（作成済みなら再承認しないでください）"
        ) from e
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        hint = _classify_failure(stderr)
        detail = stderr[:500] or f"exit {proc.returncode}"
        raise GitHubIssueError(
            f"{hint}: {detail}" if hint else f"gh がエラーを返しました: {detail}"
        )
    match = _ISSUE_URL_PATTERN.search(proc.stdout or "")
    if match is None:
        raise GitHubIssueError(
            "issueのURLを取得できませんでした。GitHub上で作成済みか確認してください: "
            + (proc.stdout or "").strip()[:200]
        )
    return IssueRef(number=int(match.group(1)), url=match.group(0))
