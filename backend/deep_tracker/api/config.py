from importlib.metadata import PackageNotFoundError, version

from fastapi import APIRouter
from pydantic import BaseModel

from deep_tracker.config import get_settings

router = APIRouter()


class PublicConfig(BaseModel):
    """frontend が参照してよい設定値。Webhook URL など秘匿値は含めない。"""

    instance: str
    version: str
    retention_days: int
    summary_interval: str
    slack_enabled: bool
    feed_fetch_interval_minutes: int
    # 調査指示（#183）。無効のとき、または投稿先が未設定のときは UI で案内する
    investigation_enabled: bool
    investigation_repository: str | None


def app_version() -> str:
    try:
        return version("deep-tracker")
    except PackageNotFoundError:
        return "unknown"


@router.get("/config", response_model=PublicConfig)
def get_config() -> PublicConfig:
    s = get_settings()
    return PublicConfig(
        instance=s.instance,
        version=app_version(),
        retention_days=s.retention.days,
        summary_interval=s.summary.interval.value,
        slack_enabled=s.slack.enabled,
        feed_fetch_interval_minutes=s.feed.fetch_interval_minutes,
        investigation_enabled=s.investigation.enabled,
        investigation_repository=s.investigation.repository,
    )
