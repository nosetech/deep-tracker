"""scripts/lib.sh のプロセス名まわり（.env・名前の解決・frontend の起動コマンド）のテスト。

frontend は npm run を経由せず node で直接起動する
（PID ファイルに next 自身の PID が入り、ps の名前も変わる）。
偽の node が受け取った引数・環境変数を記録し、実際には起動しない。
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib.sh"
ENV_VARS = ("FRONTEND_PROCESS_NAME", "BACKEND_PROCESS_NAME", "LAN_IP", "TAILSCALE_IP")


def _bash(
    script: str, env: dict[str, str] | None = None, capture: bool = True
) -> subprocess.CompletedProcess[str]:
    e = {k: v for k, v in os.environ.items() if k not in ENV_VARS}
    e.update(env or {})
    # 起動したバックグラウンドプロセスがパイプを握り続けると run が戻らないため、起動時は取得しない
    kw = {"capture_output": True} if capture else {"stdout": subprocess.DEVNULL}
    return subprocess.run(["bash", "-c", script], text=True, env=e, **kw)


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "lib.sh").write_text(LIB.read_text())
    return root


def _run_in(root: Path, body: str, env: dict[str, str] | None = None, capture: bool = True):
    pre = f'set -euo pipefail\nsource "{root}/scripts/lib.sh"\n'
    return _bash(pre + body, env, capture)


@pytest.mark.parametrize(
    ("dotenv", "shell_env", "expected"),
    [
        ("", {}, "<unset>"),  # 未設定
        ("FRONTEND_PROCESS_NAME=my-front\n", {}, "my-front"),
        ('FRONTEND_PROCESS_NAME="quoted"\n', {}, "quoted"),
        ("FRONTEND_PROCESS_NAME=\n", {}, ""),  # 空文字は未設定と区別して保持する
        (
            "FRONTEND_PROCESS_NAME=from-env-file\n",
            {"FRONTEND_PROCESS_NAME": "from-shell"},
            "from-shell",
        ),
        (
            "FRONTEND_PROCESS_NAME=from-env-file\n",
            {"FRONTEND_PROCESS_NAME": ""},
            "",
        ),  # シェルの空が優先
    ],
)
def test_load_env_process_name(tmp_path, dotenv, shell_env, expected):
    root = _root(tmp_path)
    (root / ".env").write_text(dotenv)
    out = _run_in(root, 'load_env\nprintf %s "${FRONTEND_PROCESS_NAME-<unset>}"', shell_env)
    assert out.returncode == 0, out.stderr
    assert out.stdout == expected


def test_load_env_still_ignores_empty_lan_ip(tmp_path):
    root = _root(tmp_path)
    (root / ".env").write_text("LAN_IP=\nTAILSCALE_IP=100.1.2.3\n")
    out = _run_in(root, 'load_env\nprintf "%s|%s" "${LAN_IP-<unset>}" "$TAILSCALE_IP"')
    assert out.stdout == "<unset>|100.1.2.3"


@pytest.mark.parametrize(
    ("env", "suffix", "expected"),
    [
        ({}, "", "deep-tracker-frontend"),
        ({}, "-dev", "deep-tracker-frontend-dev"),
        ({"FRONTEND_PROCESS_NAME": "dt-v2"}, "-dev", "dt-v2-dev"),
        ({"FRONTEND_PROCESS_NAME": ""}, "", ""),
        ({"FRONTEND_PROCESS_NAME": ""}, "-dev", ""),  # 空なら -dev も付けない
    ],
)
def test_frontend_process_name(tmp_path, env, suffix, expected):
    root = _root(tmp_path)
    out = _run_in(root, f'frontend_process_name "{suffix}"', env)
    assert out.returncode == 0, out.stderr
    assert out.stdout == expected


def test_frontend_process_name_rejects_unsafe_chars(tmp_path):
    root = _root(tmp_path)
    out = _run_in(root, "frontend_process_name", {"FRONTEND_PROCESS_NAME": "a|b&c"})
    assert out.returncode != 0
    assert "FRONTEND_PROCESS_NAME" in out.stderr


def _start_frontend(tmp_path: Path, mode: str, standalone: bool, env: dict[str, str]):
    root = _root(tmp_path)
    log_dir = tmp_path / "log"
    record = tmp_path / "record.txt"
    fake_py = root / "backend" / ".venv" / "bin" / "python"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("#!/bin/sh\nexec cat >/dev/null\n")  # ログローテータの代わり
    fake_py.chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_node = fake_bin / "node"
    fake_node.write_text(
        "#!/bin/sh\n"
        f'{{ echo "ARGS: $*"; echo "TITLE: ${{PROCESS_TITLE-<unset>}}"; '
        f'echo "NODE_ENV: ${{NODE_ENV-<unset>}}"; '
        f'echo "NODE_OPTIONS: ${{NODE_OPTIONS-<unset>}}"; }} > "{record}"\n'
        "exec sleep 60\n"
    )
    fake_node.chmod(0o755)
    (root / "frontend" / ".next").mkdir(parents=True)
    (root / "frontend" / ".next" / "BUILD_ID").write_text("x")
    if standalone:
        (root / "frontend" / "server.js").write_text("")
    common = f"""
INSTANCE=test
LOG_DIR="{log_dir}"
PID_DIR="{log_dir}"
LOG_RETENTION_DAYS=1
FRONTEND_HOST=127.0.0.1
FRONTEND_PORT=3799
BACKEND_PORT=8799
BASE_URL_HOST=localhost
FRONTEND_PUBLIC=
MODE={mode}
service_registered() {{ return 1; }}
"""
    env = {"PATH": f"{fake_bin}:{os.environ['PATH']}", **env}
    out = _run_in(root, common + "start_frontend", env, capture=False)
    assert out.returncode == 0
    pid_file = log_dir / "deep-tracker.test.frontend.pid"
    pid = int(pid_file.read_text())
    for _ in range(50):
        if record.exists() and "NODE_OPTIONS" in record.read_text():
            break
        time.sleep(0.1)
    result = (root, pid, dict(line.split(": ", 1) for line in record.read_text().splitlines()))
    return result, common, env


def _stop(root: Path, common: str, env: dict[str, str]) -> None:
    _run_in(root, common + "stop_service frontend", env, capture=False)


@pytest.mark.parametrize(("mode", "node_env"), [("start", "production"), ("dev", "<unset>")])
def test_start_frontend_runs_next_directly(tmp_path, mode, node_env):
    (root, pid, rec), common, env = _start_frontend(
        tmp_path, mode, False, {"NODE_ENV": "development"}
    )
    try:
        # npm run を経由せず、--require は NODE_OPTIONS ではなく引数で渡す
        next_bin = f"{root}/frontend/node_modules/next/dist/bin/next"
        assert rec["ARGS"] == (
            f"--require {root}/scripts/set_process_title.cjs {next_bin} {mode} -H 127.0.0.1 -p 3799"
        )
        assert rec["NODE_OPTIONS"] == "<unset>"
        assert rec["TITLE"] == "deep-tracker-frontend"
        assert rec["NODE_ENV"] == node_env
        # PID ファイルの PID は起動した node 自身（exec された sleep）
        comm = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True)
        assert os.path.basename(comm.stdout.strip()) == "sleep"
    finally:
        _stop(root, common, env)


def test_start_frontend_standalone_passes_require_as_argument(tmp_path):
    (root, _pid, rec), common, env = _start_frontend(
        tmp_path, "start", True, {"FRONTEND_PROCESS_NAME": "dt-front"}
    )
    try:
        assert rec["ARGS"] == f"--require {root}/scripts/set_process_title.cjs server.js"
        assert rec["TITLE"] == "dt-front"
        assert rec["NODE_OPTIONS"] == "<unset>"
        assert rec["NODE_ENV"] == "production"
    finally:
        _stop(root, common, env)


def test_start_frontend_empty_name_passes_empty_title(tmp_path):
    (root, _pid, rec), common, env = _start_frontend(
        tmp_path, "start", True, {"FRONTEND_PROCESS_NAME": ""}
    )
    try:
        assert rec["TITLE"] == ""
    finally:
        _stop(root, common, env)


def test_set_process_title_cjs_blocks_later_assignment(tmp_path):
    script = REPO / "scripts" / "set_process_title.cjs"
    js = "process.title = 'next-server (v1)'; console.log(process.title)"
    out = subprocess.run(
        ["node", "--require", str(script), "-e", js],
        capture_output=True,
        text=True,
        env={**os.environ, "PROCESS_TITLE": "deep-tracker-frontend"},
    )
    assert out.stdout.strip() == "deep-tracker-frontend"
    # 空・未設定なら何もしない（後続の代入がそのまま効く）
    out = subprocess.run(
        ["node", "--require", str(script), "-e", js],
        capture_output=True,
        text=True,
        env={**os.environ, "PROCESS_TITLE": ""},
    )
    assert out.stdout.strip() != "deep-tracker-frontend"
