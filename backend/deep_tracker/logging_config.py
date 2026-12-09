"""ロギング設定: JST固定のフォーマット・日次（JST 0時）ローテーション。

backend / frontend / 定期バッチの全ログで共通。`TimedRotatingFileHandler` が世代管理
（保持日数を超えたファイルの削除）まで行うため、自前のファイル走査は持たない。
"""

import logging
import logging.handlers
import re
import sys
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from deep_tracker.config.loader import LOG_DIR

JST = timezone(timedelta(hours=9))

# uvicorn は独自のハンドラを持つため、ルートへ流す（ハンドラは外す）
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


# 標準で INFO にリクエストURL（Slack Webhook URL など）を出力するサードパーティのロガー
_NOISY_LOGGERS = ("httpx", "httpcore")

MASK = "***"
_SLACK_WEBHOOK_RE = re.compile(r"https://hooks\.slack\.com/services/[^\s\"'<>)\]]+")
# フィードURLのクエリに付きうる認証情報（キー名で判定し、値だけ伏せる）
_SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:[\w.-]*(?:token|key|secret|password|passwd|auth|sig|signature)[\w.-]*)=)[^&\s\"'<>)\]]+"
)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """ログ文字列の秘匿情報（Webhook URL・設定済みの秘匿値・URLクエリの認証情報）を伏せる。"""
    for secret in secrets:
        if secret:
            text = text.replace(secret, MASK)
    text = _SLACK_WEBHOOK_RE.sub(f"https://hooks.slack.com/services/{MASK}", text)
    return _SECRET_QUERY_RE.sub(rf"\1{MASK}", text)


class RedactingFilter(logging.Filter):
    """メッセージ・引数・例外文字列に含まれる秘匿情報を伏せる。

    ハンドラに付ける（ロガーに付けると子ロガーのレコードに効かないため）。
    """

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage(), self._secrets)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text, self._secrets)
        if record.stack_info:
            record.stack_info = redact(record.stack_info, self._secrets)
        return True


def _configured_secrets() -> list[str]:
    """設定にある秘匿値（Slack Webhook URL）。設定が読めなくてもログ設定は止めない。"""
    try:
        from deep_tracker.config import get_settings

        url = get_settings().slack.webhook_url
    except Exception:  # noqa: BLE001
        return []
    return [str(url)] if url is not None else []


class JstFormatter(logging.Formatter):
    """`%(asctime)s` をOSのタイムゾーンに依存させず、常にJSTで出力する。"""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=JST)
        if datefmt:
            return dt.strftime(datefmt)
        return f"{dt.strftime('%Y-%m-%d %H:%M:%S')},{int(record.msecs):03d}"


class JstMidnightRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """日次ローテーションの0時判定と世代ファイル名（`*.log.YYYY-MM-DD`）をJSTに固定する。

    標準の `when="midnight"` は OS のタイムゾーンで0時を判定するため、OSがJST以外だと
    ログ内の時刻（JstFormatter）とファイルの区切りがずれる。
    """

    def __init__(self, filename: Path | str, *, backup_count: int) -> None:
        super().__init__(filename, when="midnight", backupCount=backup_count, encoding="utf-8")

    def computeRollover(self, currentTime: int) -> int:
        now = datetime.fromtimestamp(currentTime, tz=JST)
        next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return int(next_midnight.timestamp())

    def rotation_filename(self, default_name: str) -> str:
        # doRollover() は rolloverAt を更新する前にこれを呼ぶ。rolloverAt の1秒前が「終わった日」
        ended_day = datetime.fromtimestamp(self.rolloverAt - 1, tz=JST)
        return f"{self.baseFilename}.{ended_day.strftime('%Y-%m-%d')}"

    def getFilesToDelete(self) -> list[str]:
        # 標準実装は既定の接尾辞（YYYY-MM-DD_HH-MM-SS 形式）の正規表現で探すため、
        # JST固定の世代ファイル名（YYYY-MM-DD）に合わせて自前で探す
        base = Path(self.baseFilename)
        pattern = f"{base.name}.????-??-??"
        files = sorted(
            p for p in base.parent.glob(pattern) if p.name[len(base.name) + 1 :].count("-") == 2
        )
        if len(files) <= self.backupCount:
            return []
        return [str(p) for p in files[: len(files) - self.backupCount]]


def configure_logging(
    filename: str,
    *,
    retention_days: int,
    log_dir: Path = LOG_DIR,
    console: bool = False,
    level: int = logging.INFO,
    secrets: Iterable[str] | None = None,
) -> None:
    """ルートロガーを、日次ローテーションのファイルハンドラ（と任意でコンソール）に設定する。

    console は端末から手動実行するときだけ使う（launchd 配下では出力が `*.launchd.log` に
    重複して溜まるため無効にする）。二重呼び出しでハンドラが積み上がらないよう、既存は閉じて外す。
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = JstFormatter("%(asctime)s [%(levelname)s] %(message)s")

    handlers: list[logging.Handler] = [
        JstMidnightRotatingFileHandler(log_dir / filename, backup_count=retention_days)
    ]
    if console:
        handlers.append(logging.StreamHandler(sys.stdout))

    root = logging.getLogger()
    root.setLevel(level)
    for existing in root.handlers[:]:
        root.removeHandler(existing)
        existing.close()
    redactor = RedactingFilter(_configured_secrets() if secrets is None else secrets)
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(redactor)
        root.addHandler(h)

    for name in _UVICORN_LOGGERS:
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True

    # リクエストURLをINFOで出すため、Webhook URL などが平文でログに残るのを止める
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
