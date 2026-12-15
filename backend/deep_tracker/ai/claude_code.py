import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable

from deep_tracker.ai.base import (
    AICancelledError,
    AIError,
    AIProvider,
    AIResult,
    AITimeoutError,
    AIUnavailableError,
    RateLimitError,
)

# サブスクリプション経路を確実にするため、子プロセスへ渡さない環境変数
_STRIPPED_ENV = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
_RESET_PATTERN = re.compile(r"resets?\s+.+$", re.IGNORECASE)

Runner = Callable[..., subprocess.CompletedProcess]
Popener = Callable[..., subprocess.Popen]

# cancel_event 指定時にプロセスの終了・キャンセルを確認する間隔（秒）
_POLL_INTERVAL = 0.2
# SIGTERM 後、SIGKILL に切り替えるまでの猶予（秒）
_KILL_GRACE = 3.0


def _terminate_group(proc: subprocess.Popen, grace: float = _KILL_GRACE) -> None:
    """自分が起動したプロセスグループ（孫を含む）を SIGTERM → 猶予後 SIGKILL で終了する。"""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    # リーダーが終了していても孫が残りうるため、グループへ常に SIGKILL を送る
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


def parse_reset_text(message: str) -> str | None:
    match = _RESET_PATTERN.search(message)
    return match.group(0).strip() if match else None


class ClaudeCodeCLIProvider(AIProvider):
    """`claude -p` をワンショットで実行する。ツールは全て無効化し、権限フラグは使わない。"""

    def __init__(
        self,
        *,
        command: str = "claude",
        model: str | None = None,
        timeout_seconds: float = 300,
        runner: Runner = subprocess.run,
        popen: Popener = subprocess.Popen,
        env: dict[str, str] | None = None,
    ):
        self._command = command
        self._model = model
        self._timeout = timeout_seconds
        self._runner = runner
        self._popen = popen
        self._env = env

    def _not_found_message(self) -> str:
        return (
            f"{self._command} コマンドが見つかりません"
            "（launchd 等では PATH が限られるため、"
            "config.yaml の ai.command に絶対パスを指定してください）"
        )

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        input_text: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> AIResult:
        injected = (
            self._popen is not subprocess.Popen
            if cancel_event
            else (self._runner is not subprocess.run)
        )
        if shutil.which(self._command) is None and not injected:
            raise AIUnavailableError(self._not_found_message())

        args = [self._command, "-p", prompt, "--output-format", "json"]
        args += ["--tools", "", "--no-session-persistence"]
        if system_prompt:
            args += ["--system-prompt", system_prompt]
        if self._model:
            args += ["--model", self._model]

        env = {k: v for k, v in (self._env or os.environ).items() if k not in _STRIPPED_ENV}
        # リポジトリの CLAUDE.md を拾わないよう、専用の空ディレクトリで実行する
        with tempfile.TemporaryDirectory(prefix="deep-tracker-ai-") as cwd:
            try:
                if cancel_event is None:
                    proc = self._runner(
                        args,
                        input=input_text,
                        capture_output=True,
                        text=True,
                        timeout=self._timeout,
                        cwd=cwd,
                        env=env,
                    )
                else:
                    proc = self._run_cancellable(args, input_text, cwd, env, cancel_event)
            except FileNotFoundError as e:
                raise AIUnavailableError(self._not_found_message()) from e
            except subprocess.TimeoutExpired as e:
                raise AITimeoutError(f"{self._timeout}秒でタイムアウトしました") from e

        payload = _parse_payload(proc.stdout)
        if payload is not None and payload.get("is_error"):
            result = str(payload.get("result") or "")
            if payload.get("api_error_status") == 429:
                raise RateLimitError(
                    result or "利用制限に達しました", parse_reset_text(result) or result or None
                )
            raise AIError(result[:500] or f"claude がエラーを返しました (exit {proc.returncode})")
        if proc.returncode != 0 or payload is None:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise AIError(f"claude が異常終了しました (exit {proc.returncode}): {detail[:500]}")
        return AIResult(text=str(payload.get("result") or ""), usage=payload.get("usage") or {})

    def _run_cancellable(
        self,
        args: list[str],
        input_text: str | None,
        cwd: str,
        env: dict[str, str],
        cancel_event: threading.Event,
    ) -> subprocess.CompletedProcess:
        """Popen で起動し、短い間隔で終了・キャンセル・タイムアウトを確認する。"""
        proc = self._popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
        deadline = time.monotonic() + self._timeout
        pending_input = input_text
        try:
            while True:
                if cancel_event.is_set():
                    raise AICancelledError("キャンセルされました")
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(args, self._timeout)
                try:
                    stdout, stderr = proc.communicate(input=pending_input, timeout=_POLL_INTERVAL)
                    break
                except subprocess.TimeoutExpired:
                    pending_input = None  # 入力は初回の呼び出しで渡し済み（再試行では渡さない）
        except BaseException:
            _terminate_group(proc)
            raise
        # 正常終了でも、孫が残っていれば片付ける
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def _parse_payload(stdout: str) -> dict | None:
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None
