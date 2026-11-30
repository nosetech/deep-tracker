"use client";

import { TranslatedBadge } from "@/components/Translation";
import type { FeedbackItem } from "@/lib/api/types";
import { formatShort } from "@/lib/format";

/** 履歴の表示タイトル。日本語訳があれば優先する */
export function feedbackTitle(item: FeedbackItem): string {
  return item.article_title_ja || item.article_title;
}

function LikeIcon() {
  return (
    <svg
      aria-hidden="true"
      width="12"
      height="12"
      viewBox="0 0 24 24"
      fill="currentColor"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinejoin="round"
    >
      <path d="M7.5 10.5v9h-3.5v-9h3.5zM7.5 10.5l3.6-6.6a1.9 1.9 0 0 1 3.5 1.3l-.7 4.3h5a2 2 0 0 1 2 2.4l-1.3 6.2a2 2 0 0 1-2 1.4H7.5" />
    </svg>
  );
}

function DislikeIcon() {
  return (
    <svg
      aria-hidden="true"
      width="12"
      height="12"
      viewBox="0 0 24 24"
      fill="currentColor"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinejoin="round"
    >
      <path d="M16.5 13.5v-9h3.5v9h-3.5zM16.5 13.5l-3.6 6.6a1.9 1.9 0 0 1-3.5-1.3l.7-4.3h-5a2 2 0 0 1-2-2.4l1.3-6.2a2 2 0 0 1 2-1.4h9.1" />
    </svg>
  );
}

export function FeedbackRow({
  item,
  busy,
  onOpen,
  onUndo,
}: {
  item: FeedbackItem;
  busy: boolean;
  onOpen: (articleId: number) => void;
  onUndo: () => void;
}) {
  const like = item.value === "interested";
  const translated = !!item.article_title_ja;
  const title = feedbackTitle(item);
  // 日本語訳を表示しているときは、原題をツールチップで見られるようにする
  const tip = translated ? `原題: ${item.article_title}` : undefined;
  const lang = translated ? "ja" : undefined;
  const articleId = item.article_id;

  return (
    <div className="fb-row">
      <div className="fb-row-body">
        {articleId !== null ? (
          <button
            type="button"
            className="fb-title"
            lang={lang}
            title={tip}
            onClick={() => onOpen(articleId)}
          >
            {title}
          </button>
        ) : (
          <span className="fb-title" lang={lang} title={tip}>
            {title}
          </span>
        )}
        <div className="fb-meta">
          <span className={`fb-badge${like ? " is-like" : ""}`}>
            {like ? <LikeIcon /> : <DislikeIcon />}
            {like ? "興味あり" : "興味なし"}
          </span>
          <span className="fb-feed">{item.feed_name}</span>
          <span className="fb-at">{formatShort(item.updated_at)}</span>
          {translated && <TranslatedBadge />}
          {articleId === null && (
            <span className="fb-deleted">記事は削除済み</span>
          )}
        </div>
      </div>
      <div className="fb-actions">
        {articleId === null && item.article_url && (
          <a
            href={item.article_url}
            target="_blank"
            rel="noopener noreferrer"
            className="fb-open"
          >
            元記事を開く
            <svg
              aria-hidden="true"
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M14 4h6v6M20 4l-9 9M18 14v6H4V6h6" />
            </svg>
          </a>
        )}
        <button
          type="button"
          className="fb-undo"
          disabled={busy}
          onClick={onUndo}
        >
          {busy && <span className="skel-spin" aria-hidden="true" />}
          {busy ? "取り消し中…" : "取り消し"}
        </button>
      </div>
    </div>
  );
}
