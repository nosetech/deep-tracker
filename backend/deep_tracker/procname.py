"""サーバープロセス名の設定（`ps` でどのアプリのプロセスか判別できるようにする）。

名前は環境変数 BACKEND_PROCESS_NAME で変更できる
（展開先の .env にも書ける。`scripts/lib.sh` の load_env が読む）。
未設定なら既定名、空文字なら上書きしない（従来の `python` のまま）。
動作確認用インスタンス（DEEP_TRACKER_DEV_MODE=1）は末尾に `-dev` を付ける。
"""

import logging
import os

from deep_tracker.config.dev import is_dev_mode

PROCESS_NAME_ENV = "BACKEND_PROCESS_NAME"
DEFAULT_PROCESS_NAME = "deep-tracker-backend"
DEV_SUFFIX = "-dev"

logger = logging.getLogger(__name__)


def resolve_process_name() -> str:
    """設定するプロセス名を返す。空文字は「上書きしない」を表す。"""
    name = os.environ.get(PROCESS_NAME_ENV, DEFAULT_PROCESS_NAME)
    if name and is_dev_mode():
        name += DEV_SUFFIX
    return name


def apply_process_name() -> None:
    name = resolve_process_name()
    if not name:
        return
    try:
        import setproctitle
    except ImportError:
        # C 拡張のため必須にしない。未インストールでも起動は続ける
        logger.warning(
            "setproctitle が未インストールのためプロセス名を設定しません"
            "（backend で uv sync を実行してください）"
        )
        return
    setproctitle.setproctitle(name)
