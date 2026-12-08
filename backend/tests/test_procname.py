import logging
import sys

import pytest

from deep_tracker import procname
from deep_tracker.config.dev import DEV_MODE_ENV


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(procname.PROCESS_NAME_ENV, raising=False)
    monkeypatch.delenv(DEV_MODE_ENV, raising=False)


def test_default_name_when_unset():
    assert procname.resolve_process_name() == "deep-tracker-backend"


def test_env_overrides_default(monkeypatch):
    monkeypatch.setenv(procname.PROCESS_NAME_ENV, "deep-tracker-backend-v2")
    assert procname.resolve_process_name() == "deep-tracker-backend-v2"


def test_empty_means_no_override(monkeypatch):
    monkeypatch.setenv(procname.PROCESS_NAME_ENV, "")
    monkeypatch.setenv(DEV_MODE_ENV, "1")
    # 空文字は -dev も付けず、何も設定しない
    assert procname.resolve_process_name() == ""


def test_dev_mode_adds_suffix(monkeypatch):
    monkeypatch.setenv(DEV_MODE_ENV, "1")
    assert procname.resolve_process_name() == "deep-tracker-backend-dev"
    monkeypatch.setenv(procname.PROCESS_NAME_ENV, "x")
    assert procname.resolve_process_name() == "x-dev"


def test_apply_sets_title(monkeypatch):
    calls: list[str] = []
    fake = type(sys)("setproctitle")
    fake.setproctitle = calls.append  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "setproctitle", fake)
    procname.apply_process_name()
    assert calls == ["deep-tracker-backend"]


def test_apply_does_nothing_for_empty(monkeypatch):
    calls: list[str] = []
    fake = type(sys)("setproctitle")
    fake.setproctitle = calls.append  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "setproctitle", fake)
    monkeypatch.setenv(procname.PROCESS_NAME_ENV, "")
    procname.apply_process_name()
    assert calls == []


def test_apply_warns_when_setproctitle_missing(monkeypatch, caplog):
    # None を入れると import が ImportError になる
    monkeypatch.setitem(sys.modules, "setproctitle", None)
    with caplog.at_level(logging.WARNING, logger=procname.logger.name):
        procname.apply_process_name()  # 例外にならない
    assert "setproctitle" in caplog.text
