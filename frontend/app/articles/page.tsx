"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SHELL_REFRESH_EVENT } from "@/components/AppShell";
import { BookmarkIcon } from "@/components/BookmarkIcon";
import { ScoreBadgeSmall } from "@/components/ScoreBadge";
import { useToast } from "@/components/Toast";
import { ApiErrorPanel, LoadingSkeleton } from "@/components/states";
import { TranslatedBadge } from "@/components/Translation";
import { useInvestigationDialog } from "@/components/InvestigationDialog";
import {
  InvestigateButtons,
  InvestigationBadge,
} from "@/components/InvestigationHistory";
import { api } from "@/lib/api/client";
import type { ArticleListItem, Feed, FeedGroup } from "@/lib/api/types";
import {
  feedFilterQuery,
  groupFeeds,
  groupFilterValue,
  parseFeedFilter,
} from "@/lib/feed-groups";
import { loadSessionState, saveSessionState } from "@/lib/session-state";

const PER_PAGE = 20;
const MORE_PER_PAGE = 100;

type Period = "all" | "1" | "3" | "7" | "30";

type Filter = {
  unreadOnly: boolean;
  markedOnly: boolean;
  feed: string;
  period: Period;
  q: string;
};

const INITIAL_FILTER: Filter = {
  unreadOnly: true,
  markedOnly: false,
  feed: "all",
  period: "all",
  q: "",
};

const FILTER_STORAGE_KEY = "deep-tracker:articles-filter";
const PERIODS: readonly string[] = ["all", "1", "3", "7", "30"];

// 保存値の検証。壊れていれば null（初期状態）にする
function parseFilter(raw: unknown): Filter | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  if (
    typeof r.unreadOnly !== "boolean" ||
    typeof r.feed !== "string" ||
    typeof r.period !== "string" ||
    !PERIODS.includes(r.period) ||
    typeof r.q !== "string"
  )
    return null;
  return {
    unreadOnly: r.unreadOnly,
    // 古い形式（markedOnly なし）の保存値は未指定扱い
    markedOnly: r.markedOnly === true,
    // "all"・フィードID・グループ（"g:<id>"）
    feed: parseFeedFilter(r.feed) ? r.feed : "all",
    period: r.period as Period,
    q: r.q,
  };
}

function dayKey(d: Date): number {
  return d.getFullYear() * 10000 + d.getMonth() * 100 + d.getDate();
}

function dayLabel(d: Date): string {
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (dayKey(d) === dayKey(now)) return "今日";
  if (dayKey(d) === dayKey(yesterday)) return "昨日";
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

function formatTime(d: Date): string {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

// フィード本文由来の HTML タグ・実体参照を除いて抜粋用のテキストにする
function toPlainText(html: string): string {
  const doc = new DOMParser().parseFromString(html, "text/html");
  return (doc.body.textContent ?? "").replace(/\s+/g, " ").trim();
}

function truncate(s: string, n: number): string {
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

// 期間は取得のたびに現在時刻から算出する
function buildQuery(f: Filter) {
  return {
    ...feedFilterQuery(f.feed),
    since:
      f.period === "all"
        ? undefined
        : new Date(Date.now() - Number(f.period) * 86400000).toISOString(),
    q: f.q || undefined,
    unread_only: f.unreadOnly,
    marked_only: f.markedOnly,
  };
}

function refreshShell() {
  window.dispatchEvent(new Event(SHELL_REFRESH_EVENT));
}

type Group = { label: string; items: ArticleListItem[] };

function groupByDay(items: ArticleListItem[]): Group[] {
  const groups: Group[] = [];
  for (const a of items) {
    const label = a.published_at
      ? dayLabel(new Date(a.published_at))
      : "日付なし";
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.items.push(a);
    else groups.push({ label, items: [a] });
  }
  return groups;
}

export default function ArticlesPage() {
  const router = useRouter();
  const toast = useToast();
  const [feeds, setFeeds] = useState<Feed[] | null>(null);
  const [feedGroups, setFeedGroups] = useState<FeedGroup[]>([]);
  // 初回描画は SSR と一致させるため初期条件で描画し、保存済みの条件はマウント後に復元する
  // （描画中に sessionStorage を読むと hydration mismatch になり、<html> の data-theme 等が消える）
  const [filter, setFilter] = useState<Filter>(INITIAL_FILTER);
  const [qInput, setQInput] = useState("");
  // 復元が済むまでは記事の取得・条件の保存をしない（初期条件での余計な取得・保存値の上書きを防ぐ）
  const [restored, setRestored] = useState(false);
  const [items, setItems] = useState<ArticleListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [unreadTotal, setUnreadTotal] = useState(0);
  // 「マーク済みのみ」＋「未読のみ」のとき、既読を含めたマーク済みの有無（空表示の出し分け用）
  const [markedAny, setMarkedAny] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  // 絞り込み変更・再取得で古いレスポンスを捨てるための世代
  const generation = useRef(0);

  // 記事を開いて戻ったときに条件を復元する（保存済みの条件があればそれを使う）
  useEffect(() => {
    const saved = loadSessionState(FILTER_STORAGE_KEY, parseFilter);
    if (saved) {
      // 保存値の q は trim 前の入力値。デバウンス後と同じ値にして、初回の取得を1回で済ませる
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setFilter({ ...saved, q: saved.q.trim() });
      setQInput(saved.q);
    }
    setRestored(true);
  }, []);

  // 検索語はデバウンスして絞り込みに反映
  useEffect(() => {
    const t = setTimeout(() => {
      setFilter((f) =>
        f.q === qInput.trim() ? f : { ...f, q: qInput.trim() },
      );
    }, 300);
    return () => clearTimeout(t);
  }, [qInput]);

  useEffect(() => {
    if (!restored) return;
    saveSessionState(FILTER_STORAGE_KEY, { ...filter, q: qInput });
  }, [filter, qInput, restored]);

  useEffect(() => {
    Promise.all([
      api.listFeeds(),
      // グループが取得できなくてもフィード単位の絞り込みは使えるようにする
      api.listFeedGroups().catch(() => null),
    ])
      .then(([list, groupList]) => {
        setFeeds(list);
        setFeedGroups(groupList ?? []);
        // 削除済みのフィード・グループが復元された場合は絞り込みを外す
        setFilter((f) => {
          const v = parseFeedFilter(f.feed);
          const exists =
            v?.kind === "all" ||
            (v?.kind === "feed" && list.some((x) => x.id === v.id)) ||
            // グループ一覧を取得できなかったときは、保存済みのグループの絞り込みを残す
            (v?.kind === "group" &&
              (groupList === null || groupList.some((g) => g.id === v.id)));
          return exists ? f : { ...f, feed: "all" };
        });
      })
      .catch(() => setFeeds([]));
  }, []);

  const load = useCallback(async () => {
    const gen = ++generation.current;
    const query = buildQuery(filter);
    setItems([]);
    setTotal(0);
    setLoaded(false);
    setLoadError(false);
    try {
      const [list, unread, marked] = await Promise.all([
        api.listArticles({ ...query, per_page: PER_PAGE }),
        api.listArticles({ ...query, unread_only: true, per_page: 1 }),
        filter.markedOnly && filter.unreadOnly
          ? api.listArticles({ ...query, unread_only: false, per_page: 1 })
          : null,
      ]);
      if (gen !== generation.current) return;
      setItems(list.items);
      setTotal(list.total);
      setUnreadTotal(unread.total);
      setMarkedAny(marked ? marked.total > 0 : list.total > 0);
      setLoadError(false);
      setLoaded(true);
    } catch {
      if (gen !== generation.current) return;
      setLoadError(true);
      setLoaded(true);
    }
  }, [filter]);

  useEffect(() => {
    if (!restored) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load, restored]);

  // 調査指示が増減したら、表示中の記事のバッジ（件数・issue）だけを取り直す。一覧は組み直さない
  const itemsCount = useRef(0);
  useEffect(() => {
    itemsCount.current = items.length;
  }, [items.length]);
  const refreshInvestigations = useCallback(async () => {
    try {
      const list = await api.listArticles({
        ...buildQuery(filter),
        per_page: Math.min(Math.max(itemsCount.current, PER_PAGE), 100),
      });
      const fresh = new Map(list.items.map((x) => [x.id, x]));
      setItems((cur) =>
        cur.map((x) => {
          const f = fresh.get(x.id);
          return f
            ? {
                ...x,
                investigation_count: f.investigation_count,
                investigation_issues: f.investigation_issues,
              }
            : x;
        }),
      );
    } catch {
      // バッジが古いだけなので、失敗は表示しない
    }
  }, [filter]);
  const inv = useInvestigationDialog(refreshInvestigations);

  // 未読のみ表示中は既読にした記事を、マーク済みのみ表示中はマークを外した記事を一覧から外す
  const filtered = filter.unreadOnly || filter.markedOnly;
  const visible = useMemo(
    () =>
      items.filter(
        (a) =>
          (!filter.unreadOnly || !a.is_read) &&
          (!filter.markedOnly || a.is_marked),
      ),
    [items, filter.unreadOnly, filter.markedOnly],
  );
  const groups = useMemo(() => groupByDay(visible), [visible]);
  const visibleUnread = useMemo(
    () => visible.filter((a) => !a.is_read),
    [visible],
  );
  const hasMore = items.length < total;
  const otherFilterActive =
    filter.feed !== "all" || filter.period !== "all" || filter.q !== "";
  const filterActive = otherFilterActive || filter.markedOnly;

  const loadMore = async () => {
    // 既読で外した分を除いた件数を、サーバー側の取得済み位置とみなす
    const gen = generation.current;
    const matched = filtered ? visible.length : items.length;
    // 既読で位置がずれても取りこぼさないよう、大きめの窓で取得して重複を除く
    const page = Math.floor(matched / MORE_PER_PAGE) + 1;
    setLoadingMore(true);
    try {
      const list = await api.listArticles({
        ...buildQuery(filter),
        page,
        per_page: MORE_PER_PAGE,
      });
      if (gen !== generation.current) return;
      setItems((cur) => {
        const seen = new Set(cur.map((a) => a.id));
        return [...cur, ...list.items.filter((a) => !seen.has(a.id))];
      });
      setTotal(list.total + (filtered ? items.length - visible.length : 0));
    } catch {
      toast("記事の取得に失敗しました", "error");
    } finally {
      setLoadingMore(false);
    }
  };

  const applyRead = (ids: number[], isRead: boolean) => {
    const set = new Set(ids);
    setItems((cur) =>
      cur.map((a) => (set.has(a.id) ? { ...a, is_read: isRead } : a)),
    );
    setUnreadTotal((n) => Math.max(0, n + (isRead ? -ids.length : ids.length)));
  };

  const setOne = async (a: ArticleListItem, isRead: boolean) => {
    try {
      await api.setArticleRead(a.id, isRead);
    } catch {
      toast("既読状態の更新に失敗しました", "error");
      return false;
    }
    applyRead([a.id], isRead);
    refreshShell();
    return true;
  };

  const toggle = async (a: ArticleListItem) => {
    const next = !a.is_read;
    if (!(await setOne(a, next))) return;
    toast(next ? "既読にしました" : "未読に戻しました", "info", {
      label: "元に戻す",
      onClick: () => void setOne({ ...a, is_read: next }, a.is_read),
    });
  };

  const setMark = async (a: ArticleListItem, isMarked: boolean) => {
    try {
      await api.setArticleMarked(a.id, isMarked);
    } catch {
      toast(
        isMarked
          ? "マークできませんでした。時間をおいて再度お試しください。"
          : "マークを外せませんでした。時間をおいて再度お試しください。",
        "error",
      );
      return false;
    }
    setItems((cur) =>
      cur.map((x) => (x.id === a.id ? { ...x, is_marked: isMarked } : x)),
    );
    return true;
  };

  const toggleMark = async (a: ArticleListItem) => {
    const next = !a.is_marked;
    if (!(await setMark(a, next))) return;
    toast(next ? "マークしました" : "マークを外しました", "info", {
      label: "元に戻す",
      onClick: () => void setMark({ ...a, is_marked: next }, a.is_marked),
    });
  };

  const open = async (a: ArticleListItem) => {
    if (!a.is_read) void setOne(a, true);
    router.push(`/articles/${a.id}`);
  };

  const readAll = async () => {
    const ids = visibleUnread.map((a) => a.id);
    if (!ids.length) return;
    const results = await Promise.allSettled(
      ids.map((id) => api.setArticleRead(id, true)),
    );
    const done = ids.filter((_, i) => results[i].status === "fulfilled");
    if (done.length) {
      applyRead(done, true);
      refreshShell();
    }
    if (done.length < ids.length) {
      toast("一部の記事を既読にできませんでした", "error");
      if (!done.length) return;
    }
    toast(`${done.length}件を既読にしました`, "success", {
      label: "元に戻す",
      onClick: () =>
        void api
          .markUnread(done)
          .then(() => {
            applyRead(done, false);
            refreshShell();
            toast("既読を取り消しました");
          })
          .catch(() => toast("取り消しに失敗しました", "error")),
    });
  };

  const clearFilter = () => {
    setQInput("");
    setFilter((f) => ({
      ...f,
      feed: "all",
      period: "all",
      q: "",
      markedOnly: false,
    }));
  };

  const noFeeds = feeds !== null && feeds.length === 0;
  const noArticles =
    feeds !== null && feeds.reduce((n, f) => n + f.article_count, 0) === 0;
  const hasFeeds = !noFeeds && !noArticles;

  let empty: {
    title: string;
    text: string;
    label: string;
    onClick: () => void;
  } | null = null;
  if (
    loaded &&
    !loadError &&
    visible.length === 0 &&
    !hasMore &&
    feeds !== null
  ) {
    if (noFeeds)
      empty = {
        title: "フィードが登録されていません",
        text: "購読したいサイトの RSS / Atom を登録すると、ここに新着記事が表示されます。",
        label: "フィードを登録する",
        onClick: () => router.push("/feeds"),
      };
    else if (noArticles)
      empty = {
        title: "まだ記事がありません",
        text: "次回の定期取得を待つか、購読フィード画面から「今すぐ取得」を実行してください。",
        label: "購読フィードを開く",
        onClick: () => router.push("/feeds"),
      };
    else if (filter.markedOnly && !markedAny)
      empty = {
        title: "マーク済みの記事はありません",
        text: otherFilterActive
          ? "この条件に一致するマーク済みの記事はありません。"
          : "記事のブックマークアイコンを押すと、あとで読み返したい記事をマークできます。",
        label: "「マーク済みのみ」を解除",
        onClick: () => setFilter((f) => ({ ...f, markedOnly: false })),
      };
    else if (filter.unreadOnly && !hasMore)
      empty = {
        title: "未読の記事はありません",
        text: filterActive
          ? "この条件の記事はすべて読みました。"
          : "すべての記事を読みました。今週のサマリで全体の流れを振り返れます。",
        label: "すべての記事を表示",
        onClick: () => setFilter((f) => ({ ...f, unreadOnly: false })),
      };
    else
      empty = {
        title: "条件に一致する記事はありません",
        text: "キーワードや期間、フィードの条件を変えてお試しください。",
        label: "条件をクリア",
        onClick: clearFilter,
      };
  }

  const shownCount = filtered ? total - (items.length - visible.length) : total;
  const resultLabel = `${shownCount}件${hasMore ? "中" : "を表示"}${
    hasMore ? ` ${visible.length}件を表示` : ""
  }${filter.unreadOnly ? "" : `（未読 ${unreadTotal}件）`}`;

  return (
    <div className="articles-page">
      <h1 className="page-title articles-title">記事一覧</h1>

      {loadError && <ApiErrorPanel onRetry={() => void load()} />}

      {!loaded && <LoadingSkeleton list />}

      {hasFeeds && !loadError && (
        <div className="art-filter">
          <div className="art-row">
            <div className="art-search">
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="var(--tx3)"
                strokeWidth="2"
                strokeLinecap="round"
              >
                <circle cx="11" cy="11" r="6.5" />
                <path d="M16 16l4 4" />
              </svg>
              <input
                type="search"
                value={qInput}
                onChange={(e) => setQInput(e.target.value)}
                placeholder="キーワードで検索（タイトル・本文）"
                aria-label="キーワード検索"
              />
            </div>
            <div className="art-seg" aria-label="表示切り替え">
              <button
                type="button"
                className={filter.unreadOnly ? "is-on" : ""}
                aria-pressed={filter.unreadOnly}
                onClick={() => setFilter((f) => ({ ...f, unreadOnly: true }))}
              >
                未読のみ（{unreadTotal}）
              </button>
              <button
                type="button"
                className={filter.unreadOnly ? "" : "is-on"}
                aria-pressed={!filter.unreadOnly}
                onClick={() => setFilter((f) => ({ ...f, unreadOnly: false }))}
              >
                すべて
              </button>
            </div>
          </div>
          <div className="art-row">
            <select
              className="art-select"
              value={filter.feed}
              onChange={(e) =>
                setFilter((f) => ({ ...f, feed: e.target.value }))
              }
              aria-label="フィードで絞り込み"
            >
              <option value="all">すべてのフィード</option>
              {feedGroups.length === 0
                ? (feeds ?? []).map((f) => (
                    <option key={f.id} value={f.id}>
                      {truncate(f.name, 24)}
                    </option>
                  ))
                : groupFeeds(feedGroups, feeds ?? []).map(
                    ({ group, feeds: fs }) => (
                      <optgroup
                        key={group?.id ?? "none"}
                        label={group ? group.name : "未分類"}
                      >
                        {group && (
                          <option value={groupFilterValue(group.id)}>
                            {group.name}（すべて）
                          </option>
                        )}
                        {fs.map((f) => (
                          <option key={f.id} value={f.id}>
                            {truncate(f.name, 24)}
                          </option>
                        ))}
                      </optgroup>
                    ),
                  )}
            </select>
            <select
              className="art-select art-select-period"
              value={filter.period}
              onChange={(e) =>
                setFilter((f) => ({ ...f, period: e.target.value as Period }))
              }
              aria-label="期間"
            >
              <option value="all">期間：すべて</option>
              <option value="1">過去24時間</option>
              <option value="3">過去3日</option>
              <option value="7">過去7日</option>
              <option value="30">過去30日</option>
            </select>
            <button
              type="button"
              className={`art-marked-filter${filter.markedOnly ? " is-on" : ""}`}
              aria-pressed={filter.markedOnly}
              onClick={() =>
                setFilter((f) => ({ ...f, markedOnly: !f.markedOnly }))
              }
            >
              <BookmarkIcon
                filled={filter.markedOnly}
                size={14}
                strokeWidth={2}
              />
              マーク済みのみ
            </button>
            <div className="art-spacer" />
            <button
              type="button"
              className="art-readall"
              disabled={visibleUnread.length === 0}
              onClick={() => void readAll()}
            >
              <svg
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M2 13l4 4 8-9M10 16l1 1 10-11" />
              </svg>
              表示中の{visibleUnread.length}件を既読にする
            </button>
          </div>
          <div className="art-result">
            <span>{resultLabel}</span>
            {filterActive && (
              <button type="button" className="art-link" onClick={clearFilter}>
                条件をクリア
              </button>
            )}
          </div>
        </div>
      )}

      {empty && (
        <div className="art-empty">
          <div className="art-empty-title">{empty.title}</div>
          <p>{empty.text}</p>
          <button
            type="button"
            className="art-empty-btn"
            onClick={empty.onClick}
          >
            {empty.label}
          </button>
        </div>
      )}

      {groups.map((g) => (
        <div key={g.label}>
          <div className="art-day">{g.label}</div>
          {g.items.map((a) => {
            const d = a.published_at ? new Date(a.published_at) : null;
            return (
              <div
                key={a.id}
                className={`art-item${a.is_read ? "" : " is-unread"}`}
              >
                <button
                  type="button"
                  className="art-open"
                  onClick={() => void open(a)}
                >
                  <span className="art-dot" aria-hidden="true" />
                  <span className="art-body">
                    <span className="art-title">{a.title_ja ?? a.title}</span>
                    <span className="art-meta">
                      <span className="art-meta-feed">{a.feed_name}</span>
                      {d && (
                        <span className="art-meta-time">{formatTime(d)}</span>
                      )}
                      {a.recommendation && (
                        <ScoreBadgeSmall
                          score={a.recommendation.score}
                          stale={a.recommendation.stale}
                          reason={a.recommendation.reason}
                        />
                      )}
                      {a.translated_at && <TranslatedBadge />}
                      <InvestigationBadge issues={a.investigation_issues} />
                    </span>
                    {a.excerpt && (
                      <span className="art-excerpt">
                        {toPlainText(a.excerpt)}
                      </span>
                    )}
                  </span>
                </button>
                <div className="art-icons">
                  <button
                    type="button"
                    className={`art-mark${a.is_marked ? " is-on" : ""}`}
                    aria-pressed={a.is_marked}
                    aria-label={a.is_marked ? "マークを外す" : "マークする"}
                    title={a.is_marked ? "マークを外す" : "マークする"}
                    onClick={() => void toggleMark(a)}
                  >
                    <BookmarkIcon filled={a.is_marked} />
                  </button>
                  <InvestigateButtons
                    onClick={() =>
                      inv.open({
                        id: a.id,
                        title: a.title_ja ?? a.title,
                        feedName: a.feed_name,
                      })
                    }
                  />
                </div>
                <button
                  type="button"
                  className="art-toggle"
                  onClick={() => void toggle(a)}
                >
                  {a.is_read ? "未読に戻す" : "既読にする"}
                </button>
                <button
                  type="button"
                  className="art-toggle-m"
                  aria-label={a.is_read ? "未読に戻す" : "既読にする"}
                  onClick={() => void toggle(a)}
                >
                  <span className="art-check">
                    <svg
                      width="12"
                      height="12"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="3"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      <path d="M5 12l5 5 9-10" />
                    </svg>
                  </span>
                </button>
              </div>
            );
          })}
        </div>
      ))}

      {hasMore && !loadError && (
        <div className="art-more">
          <button
            type="button"
            className="art-empty-btn"
            disabled={loadingMore}
            onClick={() => void loadMore()}
          >
            {loadingMore ? "読み込み中…" : "さらに表示"}
          </button>
        </div>
      )}
      {inv.dialog}
    </div>
  );
}
