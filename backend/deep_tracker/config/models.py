import re
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class _Section(BaseModel):
    # 綴り間違いのキーを黙って無視しないよう、未知のキーはエラーにする
    model_config = ConfigDict(extra="forbid")


class SummaryInterval(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class BackendSettings(_Section):
    # バックエンドは常に 127.0.0.1 に bind する（LAN公開はフロントのみ。architecture.md 2-5）
    port: int = Field(8700, ge=1, le=65535)


class FrontendSettings(_Section):
    # 待ち受けアドレスは設定ファイルではなく環境変数 LAN_IP / TAILSCALE_IP で指定する
    port: int = Field(3700, ge=1, le=65535)

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_host(cls, data: object) -> object:
        if isinstance(data, dict) and "host" in data:
            raise ValueError(
                "frontend.host は廃止されました。LAN公開は環境変数 LAN_IP または "
                "TAILSCALE_IP で指定してください（docs/setup.md）"
            )
        return data


class DbSettings(_Section):
    # 相対パスは展開先ディレクトリ基準で解決される
    path: str = "data/deep-tracker.db"


class RetentionSettings(_Section):
    days: int = Field(365, ge=1)


DEFAULT_LOG_RETENTION_DAYS = 7


class LoggingSettings(_Section):
    # 日次（JST 0時）ローテーションしたログを何日分残すか
    retention_days: int = Field(DEFAULT_LOG_RETENTION_DAYS, ge=1)


DEFAULT_BACKUP_DIR = "~/Backups/deep-tracker"
DEFAULT_BACKUP_RETENTION_DAYS = 30


class BackupSettings(_Section):
    # DBバックアップの置き場所。instance ごとに <dir>/<instance>/ を切って書く。
    # 相対パスは展開先ディレクトリ基準、`~` はホームに展開される
    dir: str = Field(DEFAULT_BACKUP_DIR, min_length=1)
    # この日数より古いバックアップを削除する
    retention_days: int = Field(DEFAULT_BACKUP_RETENTION_DAYS, ge=1)


class SummarySettings(_Section):
    interval: SummaryInterval = SummaryInterval.WEEKLY


class SlackSettings(_Section):
    enabled: bool = False
    webhook_url: HttpUrl | None = None
    # サマリ生成の失敗も通知するか
    notify_on_failure: bool = True
    # 通知に含めるGUIリンクのベースURL。
    # 未指定なら LAN_IP / TAILSCALE_IP（なければ localhost）と frontend.port から組み立てる
    base_url: HttpUrl | None = None

    @model_validator(mode="after")
    def _require_webhook_url(self) -> "SlackSettings":
        if self.enabled and self.webhook_url is None:
            raise ValueError("slack.enabled が true の場合は slack.webhook_url が必要です")
        return self


class AIProviderName(StrEnum):
    CLAUDE_CODE = "claude_code"


class AISettings(_Section):
    provider: AIProviderName = AIProviderName.CLAUDE_CODE
    # Claude Code CLI の実行パス。launchd では PATH が限られるため、絶対パスの指定を推奨
    command: str = Field("claude", min_length=1)
    model: str | None = None  # 未指定ならCLIの既定
    timeout_seconds: float = Field(300, gt=0)
    # AIジョブの同時実行数。サブスクリプションの制限を踏まえ、既定は逐次（1）
    max_concurrent_jobs: int = Field(1, ge=1)


class TranslationSettings(_Section):
    # 日本語以外の新着記事を取得時に自動で翻訳ジョブに投入するか。false でも手動翻訳はできる
    enabled: bool = True
    # 1回の取得で自動投入する翻訳ジョブの上限（新しい順）。超過分は未翻訳のまま残る
    max_per_fetch: int = Field(20, ge=1)


class RecommendSettings(_Section):
    # おすすめ（記事のスコアリング）を有効にするか。false なら自動採点しない
    enabled: bool = True
    # 採点対象は直近N日に公開された記事
    window_days: int = Field(14, ge=1)
    # 1回の取得後に自動採点する件数の上限（新しい順）。既存スコアは自動では上書きしない
    max_per_fetch: int = Field(50, ge=1)
    # 1回のAI呼び出しで採点する記事数
    batch_size: int = Field(10, ge=1, le=50)
    # おすすめとして表示するスコアの下限（画面のフィルタで変更可）
    min_score: int = Field(60, ge=0, le=100)


_REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class InvestigationSettings(_Section):
    # 調査指示（記事の調査依頼issueの作成）を有効にするか。調査先リポジトリを決めて有効化する
    enabled: bool = False
    # issueを作成するリポジトリ（owner/name）。enabled: true のとき必須
    repository: str | None = None
    # 作成するissueに付けるラベル名
    labels: list[Annotated[str, Field(min_length=1, pattern=r"^[^,\r\n]+$")]] = []
    # gh CLI の実行パス。launchd では PATH が限られるため、絶対パスの指定を推奨
    github_command: str = Field("gh", min_length=1)

    @model_validator(mode="after")
    def _validate_repository(self) -> "InvestigationSettings":
        if self.repository is not None and not _REPOSITORY_PATTERN.fullmatch(self.repository):
            raise ValueError("investigation.repository は owner/name 形式で指定してください")
        if self.enabled and self.repository is None:
            raise ValueError(
                "investigation.enabled が true の場合は investigation.repository が必要です"
            )
        return self


class FeedSettings(_Section):
    fetch_interval_minutes: int = Field(60, ge=1)


class Settings(_Section):
    instance: str = Field("default", pattern=r"^[A-Za-z0-9._-]+$")
    backend: BackendSettings = BackendSettings()
    frontend: FrontendSettings = FrontendSettings()
    db: DbSettings = DbSettings()
    retention: RetentionSettings = RetentionSettings()
    logging: LoggingSettings = LoggingSettings()
    backup: BackupSettings = BackupSettings()
    summary: SummarySettings = SummarySettings()
    slack: SlackSettings = SlackSettings()
    feed: FeedSettings = FeedSettings()
    ai: AISettings = AISettings()
    translation: TranslationSettings = TranslationSettings()
    recommend: RecommendSettings = RecommendSettings()
    investigation: InvestigationSettings = InvestigationSettings()
