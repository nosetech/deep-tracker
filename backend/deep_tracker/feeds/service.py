import logging
from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from deep_tracker.config.models import RecommendSettings, TranslationSettings
from deep_tracker.db.models import Article, Feed, utcnow
from deep_tracker.feeds.fetcher import FetchStatus, fetch_feed
from deep_tracker.feeds.parser import FeedParseError, ParsedEntry, parse_feed, parse_feed_title
from deep_tracker.recommend import enqueue_new_scoring
from deep_tracker.translate import detect_language, enqueue_new_articles

logger = logging.getLogger(__name__)


def fetch_and_store(
    session: Session,
    feed: Feed,
    *,
    client: httpx.Client | None = None,
    translation: TranslationSettings | None = None,
    recommend: RecommendSettings | None = None,
) -> int:
    """1フィードを取得して新規記事のみ保存し、追加件数を返す。

    失敗しても例外は送出せず、feed.last_fetch_ok / last_fetch_error に記録する。
    translation を指定すると、日本語以外の新規記事を翻訳ジョブに投入する。
    recommend を指定すると、未採点の新規記事を採点ジョブに投入する。
    """
    now = utcnow()
    try:
        result = fetch_feed(
            feed.url, etag=feed.etag, last_modified=feed.last_modified, client=client
        )
        new_articles: list[Article] = []
        if result.status is FetchStatus.OK:
            entries = parse_feed(result.content)
            new_articles = _store_entries(session, feed, entries, now)
            feed.etag = result.etag
            feed.last_modified = result.last_modified
        feed.last_fetch_ok = True
        feed.last_fetch_error = None
        feed.last_fetched_at = now
        session.commit()
        _enqueue_translations(session, new_articles, translation)
        enqueue_scoring(session, recommend)
        return len(new_articles)
    except Exception as exc:  # noqa: BLE001 - 他フィードの取得を止めないため全て記録する
        session.rollback()
        feed.last_fetch_ok = False
        feed.last_fetch_error = describe_error(exc)
        feed.last_fetched_at = now
        session.commit()
        logger.warning("フィード取得に失敗: %s (%s)", feed.url, feed.last_fetch_error)
        return 0


def register_feed(
    session: Session,
    url: str,
    name: str | None = None,
    *,
    client: httpx.Client | None = None,
    translation: TranslationSettings | None = None,
    recommend: RecommendSettings | None = None,
    group_id: int | None = None,
) -> Feed:
    """URLを取得・解析できることを確認してから購読を登録し、初回の記事も保存する。

    取得・解析に失敗した場合は何も登録せず、httpx.HTTPError または FeedParseError を送出する。
    name が無ければフィードのタイトル（それも無ければURL）を名称にする。
    """
    now = utcnow()
    result = fetch_feed(url, client=client)
    entries = parse_feed(result.content)
    feed = Feed(
        name=name or parse_feed_title(result.content) or url,
        url=url,
        etag=result.etag,
        last_modified=result.last_modified,
        last_fetch_ok=True,
        last_fetched_at=now,
        group_id=group_id,
    )
    session.add(feed)
    session.flush()
    new_articles = _store_entries(session, feed, entries, now)
    session.commit()
    _enqueue_translations(session, new_articles, translation)
    enqueue_scoring(session, recommend)
    return feed


def change_feed_url(
    session: Session,
    feed: Feed,
    url: str,
    *,
    client: httpx.Client | None = None,
    translation: TranslationSettings | None = None,
    recommend: RecommendSettings | None = None,
) -> None:
    """URLを取得・解析できることを確認してから付け替え、取得した記事も保存する。

    取得・解析に失敗した場合は何も変更せず、httpx.HTTPError または FeedParseError を送出する。
    旧URLの条件付きGET用の etag / last_modified は新URLの値で置き換える。
    """
    now = utcnow()
    result = fetch_feed(url, client=client)
    entries = parse_feed(result.content)
    feed.url = url
    feed.etag = result.etag
    feed.last_modified = result.last_modified
    feed.last_fetch_ok = True
    feed.last_fetch_error = None
    feed.last_fetched_at = now
    new_articles = _store_entries(session, feed, entries, now)
    session.commit()
    _enqueue_translations(session, new_articles, translation)
    enqueue_scoring(session, recommend)


def fetch_all_feeds(session: Session, *, client: httpx.Client | None = None) -> dict[int, int]:
    """有効な全フィードを取得する。1つが失敗しても残りを続行し、{feed_id: 追加件数} を返す。"""
    feeds = session.scalars(select(Feed).where(Feed.enabled.is_(True)).order_by(Feed.id)).all()
    return {feed.id: fetch_and_store(session, feed, client=client) for feed in feeds}


def describe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTPエラー: {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "タイムアウトしました"
    if isinstance(exc, httpx.HTTPError):
        return f"接続に失敗しました: {exc}"
    if isinstance(exc, FeedParseError):
        return str(exc)
    return f"予期しないエラー: {exc}"


def enqueue_scoring(session: Session, recommend: RecommendSettings | None) -> None:
    """未採点の新規記事を採点ジョブに投入する。失敗しても記事の取得は成功として扱う。"""
    if recommend is None:
        return
    try:
        enqueue_new_scoring(session, recommend)
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception("採点ジョブの投入に失敗しました")


def _enqueue_translations(
    session: Session, articles: list[Article], translation: TranslationSettings | None
) -> None:
    if translation is None or not articles:
        return
    try:
        enqueue_new_articles(session, articles, translation)
    except Exception:  # noqa: BLE001 - 翻訳の投入に失敗しても記事の取得は成功として扱う
        session.rollback()
        logger.exception("翻訳ジョブの投入に失敗しました")


def _store_entries(
    session: Session, feed: Feed, entries: list[ParsedEntry], now: datetime
) -> list[Article]:
    """新規記事のみ保存（未commit）し、保存した記事を返す。言語判定の結果も保存する。"""
    existing = set(session.scalars(select(Article.guid).where(Article.feed_id == feed.id)))
    added: list[Article] = []
    for entry in entries:
        # 同一フィード内で GUID が重複していても1件だけ保存する
        if entry.guid in existing:
            continue
        existing.add(entry.guid)
        article = Article(
            feed_id=feed.id,
            guid=entry.guid,
            title=entry.title,
            url=entry.url,
            content=entry.content,
            published_at=entry.published_at,
            fetched_at=now,
            language=detect_language(entry.title, entry.content),
        )
        session.add(article)
        added.append(article)
    return added
