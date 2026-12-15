"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SHELL_REFRESH_EVENT } from "@/components/AppShell";
import { BookmarkIcon } from "@/components/BookmarkIcon";
import { useInvestigationDialog } from "@/components/InvestigationDialog";
import {
  InvestigateButtons,
  InvestigationBadge,
} from "@/components/InvestigationHistory";
import { ClockIcon, ScoreBadgeLarge } from "@/components/ScoreBadge";
import { useToast } from "@/components/Toast";
import { ApiErrorPanel, ErrorPanel } from "@/components/states";
import { ApiError, api } from "@/lib/api/client";
import type {
  Feed,
  FeedGroup,
  RecommendationStatus,
  RecommendedArticle,
} from "@/lib/api/types";
import {
  groupFeeds,
  groupFilterValue,
  parseFeedFilter,
} from "@/lib/feed-groups";
import { formatShort } from "@/lib/format";
import {
  REC_FILTER_STORAGE_KEY,
  REC_PAGE,
  buildRecQuery,
  defaultRecFilter,
  isRecFilterActive,
  isRescoreRunning,
  lastScoredLabel,
  minOptions,
  moreLabel,
  parseRecFilter,
  recState,
  rescoreErrorView,
  type RecFilter,
  type RecPeriod,
} from "@/lib/recommend";
import { loadSessionState, saveSessionState } from "@/lib/session-state";

const POLL_MS = 2000;
// 記事詳細から戻ったときに、読み込んだ件数とスクロール位置を復元する
const SCROLL_STORAGE_KEY = "deep-tracker:recommend-scroll";
// 再計算の失敗表示を閉じたジョブ
const DISMISSED_STORAGE_KEY = "deep-tracker:recommend-dismissed";

type ScrollState = { count: number; top: number };

function parseScroll(raw: unknown): ScrollState | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  return typeof r.count === "number" && typeof r.top === "number"
    ? { count: r.count, top: r.top }
    : null;
}

function truncate(s: string, n: number): string {
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

function refreshShell() {
  window.dispatchEvent(new Event(SHELL_REFRESH_EVENT));
}

function Spinner() {
  return <span className="skel-spin" aria-hidden="true" />;
}

function RecalcIcon() {
  return (
    <svg
      aria-hidden="true"
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M20 11a8 8 0 1 0-2.3 5.7" />
      <path d="M20 4v7h-7" />
    </svg>
  );
}

function RecSkeleton() {
  return (
    <div className="rec-skel" aria-busy="true">
      <div className="skel-head">
        <Spinner />
        <span>おすすめを読み込み中…</span>
      </div>
      <div className="rec-skel-filter" />
      <div className="rec-skel-rule" />
      {["78%", "64%", "86%", "58%", "72%"].map((w, i) => (
        <div key={i} className="rec-skel-row">
          <div className="rec-skel-badge" />
          <div className="rec-skel-lines">
            <div className="skel-bar skel-row-title" style={{ width: w }} />
            <div className="skel-bar" style={{ height: 12, width: "24%" }} />
            <div className="skel-bar" style={{ height: 12, width: "80%" }} />
          </div>
        </div>
      ))}
    </div>
  );
}

type Empty = {
  title: string;
  text: string;
  label: string;
  onClick: () => void;
  busy?: boolean;
  sub?: { label: string; onClick: () => void };
};

export default function RecommendPage() {
  const router = useRouter();
  const toast = useToast();
  const [status, setStatus] = useState<RecommendationStatus | null>(null);
  const [feeds, setFeeds] = useState<Feed[]>([]);
  const [feedGroups, setFeedGroups] = useState<FeedGroup[]>([]);
  // 未計算の案内に出す興味情報の件数（取得できなければ件数を出さない）
  const [interestCount, setInterestCount] = useState<number | null>(null);
  const [initError, setInitError] = useState<unknown>(null);
  const [initKey, setInitKey] = useState(0);
  // 条件は状態（既定の下限）の取得後に、保存済みの条件があれば復元する
  const [filter, setFilter] = useState<RecFilter | null>(null);
  const [items, setItems] = useState<RecommendedArticle[]>([]);
  const [total, setTotal] = useState(0);
  // 未読の件数と、既読を含めた件数（件数表示・該当なしの出し分け用）
  const [unreadTotal, setUnreadTotal] = useState(0);
  const [allTotal, setAllTotal] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [starting, setStarting] = useState(false);
  const [dismissed, setDismissed] = useState<number | null>(null);
  const generation = useRef(0);
  const restoreScroll = useRef<ScrollState | null>(null);

  const running = status !== null && (starting || isRescoreRunning(status));
  const defaultMin = status?.min_score ?? 60;

  // 記事詳細から戻ったときの位置は1回だけ使う（他の画面から開き直したときは先頭から表示する）
  useEffect(() => {
    restoreScroll.current = loadSessionState(SCROLL_STORAGE_KEY, parseScroll);
    try {
      window.sessionStorage.removeItem(SCROLL_STORAGE_KEY);
    } catch {
      // 保存できない環境では復元しないだけ
    }
  }, []);

  // 状態・フィード・グループの取得と、条件の復元
  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api.getRecommendationStatus(),
      api.listFeeds(),
      // グループが取得できなくてもフィード単位の絞り込みは使えるようにする
      api.listFeedGroups().catch(() => null),
      api.listInterests().catch(() => null),
    ])
      .then(([st, feedList, groupList, interests]) => {
        if (cancelled) return;
        setStatus(st);
        setInterestCount(interests ? interests.length : null);
        setFeeds(feedList);
        setFeedGroups(groupList ?? []);
        setInitError(null);
        setDismissed(
          loadSessionState(DISMISSED_STORAGE_KEY, (v) =>
            typeof v === "number" ? v : null,
          ),
        );
        setFilter((cur) => {
          if (cur) return cur;
          const saved = loadSessionState(
            REC_FILTER_STORAGE_KEY,
            parseRecFilter,
          );
          const f = saved ?? defaultRecFilter(st.min_score);
          // 削除済みのフィード・グループが復元された場合は絞り込みを外す
          const v = parseFeedFilter(f.feed);
          const exists =
            v?.kind === "all" ||
            (v?.kind === "feed" && feedList.some((x) => x.id === v.id)) ||
            (v?.kind === "group" &&
              (groupList === null || groupList.some((g) => g.id === v.id)));
          return exists ? f : { ...f, feed: "all" };
        });
      })
      .catch((e: unknown) => {
        if (!cancelled) setInitError(e ?? new Error("failed"));
      });
    return () => {
      cancelled = true;
    };
  }, [initKey]);

  useEffect(() => {
    if (!filter || !status) return;
    saveSessionState(REC_FILTER_STORAGE_KEY, {
      ...filter,
      windowDays: status.window_days,
    });
  }, [filter, status]);

  const state = status ? recState(status) : null;

  const load = useCallback(async () => {
    if (!filter || !status || recState(status) !== "list") return;
    const gen = ++generation.current;
    const query = buildRecQuery(filter, status.window_days);
    const restore = restoreScroll.current;
    restoreScroll.current = null;
    const limit = Math.min(100, Math.max(REC_PAGE, restore?.count ?? 0));
    setLoaded(false);
    setLoadError(null);
    try {
      const [list, other] = await Promise.all([
        api.listRecommendations({ ...query, limit }),
        api.listRecommendations({
          ...query,
          unread_only: !filter.hideRead,
          limit: 1,
        }),
      ]);
      if (gen !== generation.current) return;
      setItems(list.items);
      setTotal(list.total);
      if (filter.hideRead) {
        setUnreadTotal(list.total);
        setAllTotal(other.total);
      } else {
        setUnreadTotal(other.total);
        setAllTotal(list.total);
      }
      setLoaded(true);
      if (restore) {
        requestAnimationFrame(() =>
          document.querySelector(".main")?.scrollTo(0, restore.top),
        );
      }
    } catch (e) {
      if (gen !== generation.current) return;
      setLoadError(e ?? new Error("failed"));
      setLoaded(true);
    }
    // 状態の再取得（ポーリング）で一覧を取り直さないよう、状態は採点の有無だけを見る
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filter, status?.window_days, state]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // 再計算の実行中は状態をポーリングし、完了・失敗を画面に反映する
  const watching = useRef(false);
  const statusRunning = status !== null && isRescoreRunning(status);
  useEffect(() => {
    if (!statusRunning) return;
    watching.current = true;
    const t = setInterval(() => {
      api
        .getRecommendationStatus()
        .then((st) => {
          setStatus(st);
          if (isRescoreRunning(st) || !watching.current) return;
          watching.current = false;
          // 採点結果が変わるので、ナビの未読おすすめ件数を取り直す
          refreshShell();
          if (st.rescore_status === "failed") {
            toast(
              st.rescore_rate_limited
                ? "おすすめを再計算できませんでした（AIの利用制限）"
                : "おすすめを再計算できませんでした",
              "error",
            );
          } else {
            toast(
              st.rescore_article_count !== null
                ? `おすすめを再計算しました（${st.rescore_article_count}件を採点）`
                : "おすすめを再計算しました",
              "success",
            );
            void load();
          }
        })
        .catch(() => {
          // 一時的な取得失敗は次の周期で取り直す
        });
    }, POLL_MS);
    return () => clearInterval(t);
  }, [statusRunning, toast, load]);

  const recalc = async () => {
    if (!status || running) return;
    setStarting(true);
    try {
      await api.rescoreRecommendations();
    } catch (e) {
      // 実行中なら、その再計算の完了を待つ
      if (!(e instanceof ApiError && e.code === "rescore_running")) {
        toast("おすすめを再計算できませんでした", "error");
      }
    }
    try {
      const st = await api.getRecommendationStatus();
      setStatus(st);
      // 状態を取る前に終わった再計算は、上のポーリングでは検知できない
      if (!isRescoreRunning(st)) refreshShell();
    } catch {
      // 状態が取れなくても、次の操作で取り直す
    } finally {
      setStarting(false);
    }
  };

  const dismissErr = () => {
    if (!status) return;
    setDismissed(status.rescore_job_id);
    saveSessionState(DISMISSED_STORAGE_KEY, status.rescore_job_id);
  };

  const setF = (patch: Partial<RecFilter>) =>
    setFilter((f) => (f ? { ...f, ...patch } : f));
  const clearFilter = () => setFilter(defaultRecFilter(defaultMin));

  // 既読を非表示のときは、既読にした記事を一覧から外す
  const visible = useMemo(
    () => (filter?.hideRead ? items.filter((a) => !a.is_read) : items),
    [items, filter?.hideRead],
  );
  const fetched = filter?.hideRead ? visible.length : items.length;
  const rest = Math.max(0, total - fetched);

  // 調査指示が増減したら、表示中の記事のバッジ（件数・issue）だけを取り直す。一覧は組み直さない
  const fetchedCount = useRef(0);
  useEffect(() => {
    fetchedCount.current = items.length;
  }, [items.length]);
  const refreshInvestigations = useCallback(async () => {
    if (!filter || !status) return;
    try {
      const list = await api.listRecommendations({
        ...buildRecQuery(filter, status.window_days),
        limit: Math.min(100, Math.max(REC_PAGE, fetchedCount.current)),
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
  }, [filter, status]);
  const inv = useInvestigationDialog(refreshInvestigations);

  const loadMore = async () => {
    if (!filter || !status) return;
    const gen = generation.current;
    setLoadingMore(true);
    try {
      const list = await api.listRecommendations({
        ...buildRecQuery(filter, status.window_days),
        offset: fetched,
        limit: REC_PAGE,
      });
      if (gen !== generation.current) return;
      setItems((cur) => {
        const seen = new Set(cur.map((a) => a.id));
        return [...cur, ...list.items.filter((a) => !seen.has(a.id))];
      });
      setTotal(list.total);
    } catch {
      toast("おすすめの取得に失敗しました", "error");
    } finally {
      setLoadingMore(false);
    }
  };

  const applyRead = (id: number, isRead: boolean) => {
    setItems((cur) =>
      cur.map((a) => (a.id === id ? { ...a, is_read: isRead } : a)),
    );
    setUnreadTotal((n) => Math.max(0, n + (isRead ? -1 : 1)));
    // 既読を非表示のとき、件数（サーバー側の該当数）は未読の数と同じ
    if (filter?.hideRead) setTotal((n) => Math.max(0, n + (isRead ? -1 : 1)));
  };

  const setOne = async (a: RecommendedArticle, isRead: boolean) => {
    try {
      await api.setArticleRead(a.id, isRead);
    } catch {
      toast("既読状態の更新に失敗しました", "error");
      return false;
    }
    applyRead(a.id, isRead);
    refreshShell();
    return true;
  };

  const toggle = async (a: RecommendedArticle) => {
    const next = !a.is_read;
    if (!(await setOne(a, next))) return;
    toast(next ? "既読にしました" : "未読に戻しました", "info", {
      label: "元に戻す",
      onClick: () => void setOne({ ...a, is_read: next }, a.is_read),
    });
  };

  const setMark = async (a: RecommendedArticle, isMarked: boolean) => {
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

  const toggleMark = async (a: RecommendedArticle) => {
    const next = !a.is_marked;
    if (!(await setMark(a, next))) return;
    toast(next ? "マークしました" : "マークを外しました", "info", {
      label: "元に戻す",
      onClick: () => void setMark({ ...a, is_marked: next }, a.is_marked),
    });
  };

  const open = (a: RecommendedArticle) => {
    saveSessionState(SCROLL_STORAGE_KEY, {
      count: items.length,
      top: document.querySelector(".main")?.scrollTop ?? 0,
    });
    if (!a.is_read) void setOne(a, true);
    router.push(`/articles/${a.id}?from=recommend`);
  };

  const feedLabel = (value: string): string | null => {
    const v = parseFeedFilter(value);
    if (v?.kind === "group") {
      const g = feedGroups.find((x) => x.id === v.id);
      return g ? `${g.name}（すべて）` : null;
    }
    if (v?.kind === "feed")
      return feeds.find((x) => x.id === v.id)?.name ?? null;
    return null;
  };

  if (initError) {
    return (
      <div className="rec-page">
        <h1 className="page-title articles-title">おすすめ</h1>
        <ApiErrorPanel
          error={initError}
          onRetry={() => {
            setInitError(null);
            setInitKey((k) => k + 1);
          }}
        />
      </div>
    );
  }

  const windowDays = status?.window_days ?? 14;
  const errView =
    status &&
    status.enabled &&
    !running &&
    status.rescore_status === "failed" &&
    status.rescore_job_id !== dismissed
      ? rescoreErrorView(status)
      : null;

  let empty: Empty | null = null;
  if (status && state === "noint")
    empty = {
      title: "おすすめはまだありません",
      text: "興味情報を登録すると、AIがおすすめの記事を選びます。",
      label: "興味情報を登録する",
      onClick: () => router.push("/interests"),
    };
  else if (status && state === "uncalc")
    empty = {
      title: "まだおすすめを計算していません",
      text: `登録済みの興味情報${interestCount ? ` ${interestCount}件` : ""}をもとに、直近${windowDays}日間の記事を採点します。記事の数によっては数分かかることがあります。`,
      label: running ? "計算中…" : "計算する",
      busy: running,
      onClick: () => void recalc(),
    };
  else if (
    filter &&
    state === "list" &&
    loaded &&
    !loadError &&
    visible.length === 0 &&
    rest === 0
  ) {
    const name = feedLabel(filter.feed);
    if (filter.hideRead && allTotal > 0)
      empty = {
        title: "未読のおすすめはありません",
        text: "この条件のおすすめはすべて読みました。既読の記事も表示できます。",
        label: "既読も表示する",
        onClick: () => setF({ hideRead: false }),
      };
    else {
      const minActive = filter.min !== "all";
      const othersActive =
        filter.feed !== "all" || filter.period !== "all" || filter.hideRead;
      empty = {
        title: "条件に一致するおすすめはありません",
        text: `${name ? `「${name}」では条件に合うおすすめがありません。` : ""}スコアの下限を下げるか、期間・フィードの条件を変えてお試しください。`,
        label: minActive ? "スコアの下限を「すべて」にする" : "条件をクリア",
        onClick: minActive ? () => setF({ min: "all" }) : clearFilter,
        sub:
          minActive && othersActive
            ? { label: "条件をクリア", onClick: clearFilter }
            : undefined,
      };
    }
  }

  const name = filter ? feedLabel(filter.feed) : null;
  const shownCount = filter?.hideRead ? total : allTotal;
  const resultLabel = `${name ? `${name} · ` : ""}スコアの高い順 · ${shownCount}件（未読 ${unreadTotal}件）`;
  const showList = state === "list" && filter !== null;
  const showStale =
    state === "list" && !running && status !== null && status.stale_count > 0;

  return (
    <div className="rec-page">
      <div className="rec-head">
        <div className="rec-head-text">
          <h1 className="page-title">おすすめ</h1>
          <p className="rec-desc">
            興味情報と「興味あり／興味なし」の記録をもとに、AIが直近
            {windowDays}日間の記事から選んだおすすめです。
          </p>
        </div>
        {status?.enabled && (
          <div className="rec-actions">
            <span className="rec-last">
              {lastScoredLabel(status.last_scored_at)}
            </span>
            <button
              type="button"
              className="rec-recalc"
              disabled={running || !status.has_interest}
              aria-busy={running}
              onClick={() => void recalc()}
            >
              {running ? <Spinner /> : <RecalcIcon />}
              {running ? "再計算中…" : "再計算"}
            </button>
          </div>
        )}
      </div>

      {running && state === "list" && (
        <div role="status" className="rec-running">
          直近{windowDays}
          日間の記事を、現在の興味情報で採点し直しています…
          一覧は完了まで前回の結果を表示します。
        </div>
      )}

      {errView && (
        <ErrorPanel
          compact
          title={errView.title}
          message={errView.text}
          detail={errView.code}
          onRetry={() => void recalc()}
        >
          <button
            type="button"
            className="err-panel-close"
            onClick={dismissErr}
          >
            閉じる
          </button>
        </ErrorPanel>
      )}

      {(!status || (showList && !loaded)) && <RecSkeleton />}

      {showList && loaded && loadError !== null && (
        <ApiErrorPanel error={loadError} onRetry={() => void load()} />
      )}

      {showStale && (
        <div className="rec-stale">
          <ClockIcon size={15} />
          <span className="rec-stale-text">
            興味情報やフィードバックが更新されています。最新の内容で採点し直すには再計算してください（古いスコア{" "}
            <strong>{status.stale_count}件</strong>）
          </span>
          <button
            type="button"
            className="rec-stale-btn"
            onClick={() => void recalc()}
          >
            再計算
          </button>
        </div>
      )}

      {state === "disabled" && (
        <div className="art-empty rec-empty">
          <div className="art-empty-title">おすすめは無効になっています</div>
          <p>
            設定ファイルの <code>recommend.enabled</code> を <code>true</code>{" "}
            にしてアプリを再起動すると、AIが興味情報をもとにおすすめの記事を選びます。
          </p>
        </div>
      )}

      {showList && loaded && loadError === null && (
        <div className="art-filter">
          <div className="art-row">
            <select
              className="art-select"
              value={filter.feed}
              onChange={(e) => setF({ feed: e.target.value })}
              aria-label="フィードで絞り込み"
            >
              <option value="all">すべてのフィード</option>
              {feedGroups.length === 0
                ? feeds.map((f) => (
                    <option key={f.id} value={f.id}>
                      {truncate(f.name, 24)}
                    </option>
                  ))
                : groupFeeds(feedGroups, feeds).map(({ group, feeds: fs }) => (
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
                  ))}
            </select>
            <select
              className="art-select art-select-period"
              value={filter.period}
              onChange={(e) => setF({ period: e.target.value as RecPeriod })}
              aria-label="期間"
            >
              <option value="all">期間：{windowDays}日以内すべて</option>
              <option value="1">過去24時間</option>
              <option value="3">過去3日</option>
              <option value="7">過去7日</option>
            </select>
            <select
              className="art-select rec-select-min"
              value={filter.min}
              onChange={(e) => setF({ min: e.target.value })}
              aria-label="スコアの下限"
            >
              <option value="all">スコア：すべて</option>
              {minOptions(defaultMin).map((n) => (
                <option key={n} value={String(n)}>
                  {n}点以上
                </option>
              ))}
            </select>
            <button
              type="button"
              className={`art-marked-filter rec-hide-read${filter.hideRead ? " is-on" : ""}`}
              aria-pressed={filter.hideRead}
              onClick={() => setF({ hideRead: !filter.hideRead })}
            >
              <svg
                aria-hidden="true"
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M3 12s3.5-6.5 9-6.5S21 12 21 12s-3.5 6.5-9 6.5S3 12 3 12z" />
                <circle cx="12" cy="12" r="2.6" />
                <path d="M4 20L20 4" />
              </svg>
              既読を非表示
            </button>
            <div className="art-spacer" />
          </div>
          <div className="art-result">
            <span>{resultLabel}</span>
            {isRecFilterActive(filter, defaultMin) && (
              <button type="button" className="art-link" onClick={clearFilter}>
                条件をクリア
              </button>
            )}
          </div>
        </div>
      )}

      {empty && (
        <div className="art-empty rec-empty">
          <div className="art-empty-title">{empty.title}</div>
          <p>{empty.text}</p>
          <div className="rec-empty-actions">
            <button
              type="button"
              className="art-empty-btn"
              disabled={empty.busy}
              onClick={empty.onClick}
            >
              {empty.busy && <Spinner />}
              {empty.label}
            </button>
            {empty.sub && (
              <button
                type="button"
                className="rec-empty-sub"
                onClick={empty.sub.onClick}
              >
                {empty.sub.label}
              </button>
            )}
          </div>
        </div>
      )}

      {showList &&
        loaded &&
        loadError === null &&
        visible.map((a) => (
          <div
            key={a.id}
            className={`art-item${a.is_read ? "" : " is-unread"}`}
          >
            <button type="button" className="art-open" onClick={() => open(a)}>
              <span className="art-dot" aria-hidden="true" />
              <ScoreBadgeLarge score={a.score} stale={a.stale} />
              <span className="art-body">
                <span className="art-title">{a.title_ja ?? a.title}</span>
                <span className="art-meta">
                  <span className="art-meta-feed">{a.feed_name}</span>
                  {a.published_at && (
                    <span className="art-meta-time">
                      {formatShort(a.published_at)}
                    </span>
                  )}
                  <InvestigationBadge issues={a.investigation_issues} />
                </span>
                <span className="rec-reason" title={a.reason}>
                  {a.reason}
                </span>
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
        ))}

      {showList && loaded && loadError === null && rest > 0 && (
        <div className="art-more rec-more">
          <button
            type="button"
            className="rec-more-btn"
            disabled={loadingMore}
            onClick={() => void loadMore()}
          >
            {loadingMore && <Spinner />}
            {loadingMore ? "読み込み中…" : moreLabel(rest)}
          </button>
        </div>
      )}
      {inv.dialog}
    </div>
  );
}
