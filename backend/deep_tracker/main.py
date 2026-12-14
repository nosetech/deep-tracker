import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from deep_tracker.api import (
    ai_jobs,
    articles,
    config,
    feed_groups,
    feedbacks,
    feeds,
    health,
    interests,
    investigations,
    recommendations,
    summaries,
    summary_groups,
    summary_prompt,
)
from deep_tracker.api.deps import _session_factory


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    from deep_tracker.ai import create_provider
    from deep_tracker.config import get_settings
    from deep_tracker.investigation import recover_interrupted_investigations
    from deep_tracker.jobs.ai_jobs import AIJobRunner, recover_interrupted_jobs
    from deep_tracker.recommend.service import JOB_KIND as RECOMMEND_JOB
    from deep_tracker.recommend.service import make_score_handler
    from deep_tracker.summary.service import JOB_KIND as SUMMARY_JOB
    from deep_tracker.summary.service import make_summary_handler
    from deep_tracker.translate.service import JOB_KIND as TRANSLATE_JOB
    from deep_tracker.translate.service import make_translate_handler

    settings = get_settings()
    factory = _session_factory()
    # 前回の終了時に実行中だったジョブは再開できないため、失敗として整理する
    with factory() as session:
        recover_interrupted_jobs(session)
        recover_interrupted_investigations(session)
    provider = create_provider(settings.ai)
    _app.state.ai_provider = provider
    runner = AIJobRunner(
        factory,
        provider,
        handlers={
            SUMMARY_JOB: make_summary_handler(factory),
            TRANSLATE_JOB: make_translate_handler(factory),
            RECOMMEND_JOB: make_score_handler(factory, settings.recommend),
        },
        concurrency=settings.ai.max_concurrent_jobs,
    )
    runner.start()
    _app.state.ai_runner = runner
    try:
        yield
    finally:
        runner.stop()


# フロントは Next.js の rewrites で /api/* を中継するため、ここでは /api 配下に公開する
app = FastAPI(title="Deep Tracker", lifespan=lifespan)
app.include_router(health.router, prefix="/api")
app.include_router(ai_jobs.router, prefix="/api")
app.include_router(config.router, prefix="/api")
app.include_router(feeds.router, prefix="/api")
app.include_router(feed_groups.router, prefix="/api")
app.include_router(articles.router, prefix="/api")
app.include_router(summaries.router, prefix="/api")
app.include_router(summary_groups.router, prefix="/api")
app.include_router(summary_prompt.router, prefix="/api")
app.include_router(interests.router, prefix="/api")
app.include_router(feedbacks.router, prefix="/api")
app.include_router(recommendations.router, prefix="/api")
app.include_router(investigations.router, prefix="/api")


def main() -> None:
    from deep_tracker.config import ConfigError, get_settings
    from deep_tracker.config.dev import is_dev_mode
    from deep_tracker.db import upgrade_db
    from deep_tracker.logging_config import configure_logging
    from deep_tracker.procname import apply_process_name

    try:
        settings = get_settings()
    except ConfigError as e:
        # 不正な設定では起動しない
        print(f"設定エラー: {e}", file=sys.stderr)
        sys.exit(1)
    if is_dev_mode():
        # 動作確認用インスタンスは運用の logs/ を汚さず、標準出力（.dev-run/ へ出る）に出す
        logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    else:
        configure_logging("backend.log", retention_days=settings.logging.retention_days)
    # ログ設定の後に呼ぶ（setproctitle 未インストールの警告をログに残すため）
    apply_process_name()
    upgrade_db(settings)
    # バックエンドは常に 127.0.0.1 に bind する（LAN公開はフロントのみ）
    uvicorn.run(
        "deep_tracker.main:app", host="127.0.0.1", port=settings.backend.port, log_config=None
    )


if __name__ == "__main__":
    main()
