import json
import subprocess

import pytest

from deep_tracker.ai import (
    AICancelledError,
    AIError,
    AITimeoutError,
    AIUnavailableError,
    ClaudeCodeCLIProvider,
    RateLimitError,
    create_provider,
)
from deep_tracker.config.models import AISettings


def make(stdout="", returncode=0, stderr="", exc=None, calls=None):
    def runner(args, **kwargs):
        if calls is not None:
            calls.append((args, kwargs))
        if exc:
            raise exc
        return subprocess.CompletedProcess(args, returncode, stdout, stderr)

    return ClaudeCodeCLIProvider(
        runner=runner, model="sonnet", env={"PATH": "/bin", "ANTHROPIC_API_KEY": "x"}
    )


def test_success_passes_args_and_stdin():
    calls = []
    out = json.dumps({"is_error": False, "result": "要約", "usage": {"output_tokens": 3}})
    r = make(out, calls=calls).generate("指示", system_prompt="sys", input_text="本文")
    assert r.text == "要約" and r.usage == {"output_tokens": 3}
    args, kw = calls[0]
    assert args[:2] == ["claude", "-p"] and "--tools" in args and "--model" in args
    assert args[args.index("--system-prompt") + 1] == "sys"
    assert kw["input"] == "本文"
    assert "ANTHROPIC_API_KEY" not in kw["env"]


def test_rate_limit():
    out = json.dumps(
        {
            "is_error": True,
            "api_error_status": 429,
            "result": "You've hit your session limit · resets 1pm (Asia/Tokyo)",
        }
    )
    with pytest.raises(RateLimitError) as e:
        make(out, returncode=1).generate("x")
    assert e.value.reset_text == "resets 1pm (Asia/Tokyo)"


def test_other_error_is_ai_error():
    out = json.dumps({"is_error": True, "api_error_status": 500, "result": "boom"})
    with pytest.raises(AIError) as e:
        make(out, returncode=1).generate("x")
    assert not isinstance(e.value, RateLimitError)


def test_timeout():
    with pytest.raises(AITimeoutError):
        make(exc=subprocess.TimeoutExpired("claude", 1)).generate("x")


def test_not_installed():
    with pytest.raises(AIUnavailableError):
        make(exc=FileNotFoundError()).generate("x")


def test_garbage_output():
    with pytest.raises(AIError):
        make("not json", returncode=1, stderr="oops").generate("x")


def test_factory():
    assert isinstance(create_provider(AISettings()), ClaudeCodeCLIProvider)


def test_factory_passes_command():
    p = create_provider(AISettings(command="/opt/bin/claude"))
    assert p._command == "/opt/bin/claude"


def test_missing_command_path_is_unavailable():
    with pytest.raises(AIUnavailableError, match="ai.command"):
        ClaudeCodeCLIProvider(command="/nonexistent/claude").generate("x")


@pytest.mark.cli
def test_real_cli():
    r = ClaudeCodeCLIProvider().generate("1+1は?数字のみ", system_prompt="簡潔に答える")
    assert "2" in r.text


# --- キャンセル可能な実行（#180）。実際の claude は呼ばず、シェルのダミーコマンドを使う ---


def _pid_alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _dummy_popen(script: str):
    """claude の代わりに sh -c script を起動する Popen。"""

    def popen(args, **kwargs):
        return subprocess.Popen(["sh", "-c", script], **kwargs)

    return popen


def _cancellable(script: str, **kw):
    return ClaudeCodeCLIProvider(popen=_dummy_popen(script), env={"PATH": "/bin:/usr/bin"}, **kw)


def _wait_until(cond, timeout=5.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def test_cancel_terminates_process_group(tmp_path):
    import threading
    import time

    pidfile = tmp_path / "grandchild.pid"
    # 孫プロセス（sleep）を起動してから自身も待機する
    script = f"sleep 60 & echo $! > {pidfile}; wait"
    event = threading.Event()
    provider = _cancellable(script)
    threading.Timer(0.6, event.set).start()
    start = time.monotonic()
    with pytest.raises(AICancelledError):
        provider.generate("x", cancel_event=event)
    assert time.monotonic() - start < 5
    pid = int(pidfile.read_text())
    assert _wait_until(lambda: not _pid_alive(pid))


def test_cancel_event_not_set_returns_result():
    import threading

    out = json.dumps({"is_error": False, "result": "ok", "usage": {}})
    provider = _cancellable(f"cat >/dev/null; echo '{out}'")
    r = provider.generate("x", input_text="本文", cancel_event=threading.Event())
    assert r.text == "ok"


def test_cancel_path_timeout_leaves_no_process(tmp_path):
    import threading

    pidfile = tmp_path / "grandchild.pid"
    provider = _cancellable(f"sleep 60 & echo $! > {pidfile}; wait", timeout_seconds=0.8)
    with pytest.raises(AITimeoutError):
        provider.generate("x", cancel_event=threading.Event())
    pid = int(pidfile.read_text())
    assert _wait_until(lambda: not _pid_alive(pid))


def test_cancel_path_command_not_found():
    import threading

    provider = ClaudeCodeCLIProvider(command="definitely-not-a-command-xyz")
    with pytest.raises(AIUnavailableError):
        provider.generate("x", cancel_event=threading.Event())
