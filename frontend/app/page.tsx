"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { PREVIEW_SLOT_ID, SHELL_REFRESH_EVENT } from "@/components/AppShell";
import { useToast } from "@/components/Toast";
import {
  ApiErrorPanel,
  ErrorPanel,
  LoadingSkeleton,
} from "@/components/states";
import { api } from "@/lib/api/client";
import { ArticlePreview } from "./_components/ArticlePreview";
import { saveSessionState } from "@/lib/session-state";
import {
  OTHER_KEY,
  groupFeeds,
  newSinceFilter,
  otherFeeds,
  resolveTab,
  sortSummaryGroups,
  tabGroupId,
} from "@/lib/summary-groups";
import type {
  ArticleDetail,
  Feed,
  GenerationState,
  SummaryConfig,
  SummaryDetail,
  SummaryGroup,
  SummaryListItem,
  SummarySource,
} from "@/lib/api/types";

const POLL_MS = 2000;
// 記事一覧の絞り込み条件の保存キー（app/articles/page.tsx と同じ）
const ARTICLES_FILTER_KEY = "deep-tracker:articles-filter";
// この幅以上のときだけ、元記事を画面遷移せずプレビューする（デザインの PC 幅）
const PREVIEW_MIN_WIDTH = 1180;
const PREVIEW_QUERY = `(min-width: ${PREVIEW_MIN_WIDTH}px)`;

function subscribeWide(cb: () => void) {
  const mq = window.matchMedia(PREVIEW_QUERY);
  mq.addEventListener("change", cb);
  return () => mq.removeEventListener("change", cb);
}
const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];
const STEP_LABELS = [
  "対象期間の記事を収集",
  "Claude Code で要約を作成",
  "サマリを保存",
];
const SCHEDULE_TEXT: Record<SummaryConfig["interval"], string> = {
  daily: "毎日 0:00 以降（前日を対象）",
  weekly: "毎週 月曜 0:00 以降（前週の月曜〜日曜を対象）",
  monthly: "毎月1日 0:00 以降（前月を対象）",
};

const p2 = (n: number) => String(n).padStart(2, "0");
const hm = (d: Date) => `${p2(d.getHours())}:${p2(d.getMinutes())}`;
const mdw = (d: Date) =>
  `${d.getMonth() + 1}月${d.getDate()}日（${WEEKDAYS[d.getDay()]}）`;

function nextRunText(iso: string): string {
  const d = new Date(iso);
  return `${d.getFullYear()}/${p2(d.getMonth() + 1)}/${p2(d.getDate())}（${WEEKDAYS[d.getDay()]}）${d.getHours()}:${p2(d.getMinutes())} 以降`;
}

function sameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

function shortDate(iso: string): string {
  const d = new Date(iso);
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (sameDay(d, now)) return `今日 ${hm(d)}`;
  if (sameDay(d, yesterday)) return `昨日 ${hm(d)}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hm(d)}`;
}

// period_end は排他的な終端なので、表示は1ミリ秒前の日付にする
function periodEnd(s: SummaryListItem): Date {
  return new Date(new Date(s.period_end).getTime() - 1);
}

// 削除したサマリ用グループのサマリ（グループは無く、元のグループ名だけが残っている）。
// 「その他」の履歴にだけ出る。最新サマリにはならない
function isDeletedGroup(s: SummaryListItem): boolean {
  return s.summary_group_id === null && s.summary_group_name !== null;
}

function periodLabel(s: SummaryListItem): string {
  const start = new Date(s.period_start);
  return `${start.getFullYear()}年${mdw(start)}〜${mdw(periodEnd(s))}`;
}

function periodShort(s: SummaryListItem): string {
  const start = new Date(s.period_start);
  const end = periodEnd(s);
  return `${start.getMonth() + 1}/${start.getDate()}〜${end.getMonth() + 1}/${end.getDate()}`;
}

// 日本語の解除見込みなどはそのまま、元の文言を強調して見せる
function failureMessage(g: GenerationState) {
  if (!g.rate_limited) return g.error ?? "原因不明のエラーが発生しました。";
  return (
    <>
      AI（Claude Code）の利用制限に達しました。
      {g.reset_text ? (
        <>
          制限は <strong>{g.reset_text}</strong> 頃に解除される見込みです。
        </>
      ) : null}
      解除後に再試行するか、次回の定期実行をお待ちください。
    </>
  );
}

function refreshShell() {
  window.dispatchEvent(new Event(SHELL_REFRESH_EVENT));
}

// プレビューで本文が狭くなっても、選んだ元記事が見える位置に寄せる
function revealSource(id: number) {
  requestAnimationFrame(() =>
    requestAnimationFrame(() => {
      const main = document.querySelector<HTMLElement>(".main");
      const row = main?.querySelector<HTMLElement>(`[data-src-id="${id}"]`);
      if (!main || !row) return;
      const rel =
        row.getBoundingClientRect().top - main.getBoundingClientRect().top;
      const visible = main.clientHeight - 24;
      if (rel < 16 || rel + row.offsetHeight > visible) {
        main.scrollTop += rel - Math.max(16, Math.round(visible * 0.35));
      }
    }),
  );
}

function scrollTop() {
  document.querySelector(".main")?.scrollTo(0, 0);
}

function GenerateIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M20 11a8 8 0 1 0-2.3 5.7" />
      <path d="M20 4v7h-7" />
    </svg>
  );
}

function SlidersIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M4 7h9M17 7h3M4 17h4M12 17h8" />
      <circle cx="15" cy="7" r="2" />
      <circle cx="10" cy="17" r="2" />
    </svg>
  );
}

export default function SummaryPage() {
  const router = useRouter();
  const toast = useToast();
  const [list, setList] = useState<SummaryListItem[]>([]);
  const [detail, setDetail] = useState<SummaryDetail | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [generation, setGeneration] = useState<GenerationState | null>(null);
  const [dismissed, setDismissed] = useState<number | null>(null);
  // 設定取得前は null（誤った周期を一瞬出さない）
  const [schedule, setSchedule] = useState<SummaryConfig | null>(null);
  const [noFeeds, setNoFeeds] = useState(false);
  // サマリ用グループ。0件のときは切り替えUIを出さず、従来どおり「その他」だけを表示する
  const [sgroups, setSgroups] = useState<SummaryGroup[]>([]);
  const [allFeeds, setAllFeeds] = useState<Feed[]>([]);
  // 選択中のタブ。null（未選択）の間は、名前順で先頭のグループ（無ければ「その他」）を表示する
  const [tab, setTab] = useState<string | null>(null);
  // 最初に表示するタブを決めるため、サマリ用グループを取得し終えるまでサマリは取得しない
  const [groupsReady, setGroupsReady] = useState(false);
  const activeTab = useMemo(() => resolveTab(sgroups, tab), [sgroups, tab]);
  const groupId = useMemo(() => tabGroupId(activeTab), [activeTab]);
  const sortedGroups = useMemo(() => sortSummaryGroups(sgroups), [sgroups]);
  const activeGroup = sgroups.find((g) => g.id === groupId) ?? null;
  const tabName = activeGroup ? activeGroup.name : "その他";
  // 画面遷移せずプレビュー表示している元記事
  const [previewId, setPreviewId] = useState<number | null>(null);
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const wide = useSyncExternalStore(
    subscribeWide,
    () => window.matchMedia(PREVIEW_QUERY).matches,
    () => false,
  );
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [starting, setStarting] = useState(false);
  // 古いレスポンスで画面を上書きしないための世代
  const generationRef = useRef(0);
  const prevState = useRef<GenerationState["state"] | null>(null);

  // 増やすと、表示中のグループのサマリを読み直す
  const [reloadKey, setReloadKey] = useState(0);
  // 読み直したときに選択したままにするサマリ（null は最新）
  const keepRef = useRef<number | null>(null);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSlot(document.getElementById(PREVIEW_SLOT_ID));
  }, []);

  useEffect(() => {
    void api
      .listSummaryGroups()
      .then(setSgroups)
      .catch(() => {})
      .finally(() => setGroupsReady(true));
  }, []);

  useEffect(() => {
    if (!groupsReady) return;
    const gen = ++generationRef.current;
    const keep = keepRef.current;
    keepRef.current = null;
    void (async () => {
      try {
        const [items, state, cfg, feeds, groups] = await Promise.all([
          api.listSummaries(groupId),
          api.getGeneration(dismissed, groupId),
          api.getSummaryConfig(),
          api.listFeeds(),
          api.listSummaryGroups(),
        ]);
        const target =
          items.find((s) => s.id === keep) ??
          items.find((s) => !isDeletedGroup(s)) ??
          null;
        const d = target ? await api.getSummary(target.id) : null;
        if (gen !== generationRef.current) return;
        setList(items);
        setDetail(d);
        setSelected(d && !d.is_latest ? d.id : null);
        setGeneration(state);
        setSchedule(cfg);
        setNoFeeds(feeds.length === 0);
        setAllFeeds(feeds);
        setSgroups(groups);
        setLoadError(false);
      } catch {
        if (gen !== generationRef.current) return;
        setLoadError(true);
      }
      setLoaded(true);
    })();
  }, [dismissed, groupId, reloadKey, groupsReady]);

  // 生成中は状態を定期的に確認し、完了したらサマリを読み直す
  const running = generation?.state === "running";
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => {
      api
        .getGeneration(dismissed, groupId)
        .then(setGeneration)
        .catch(() => {});
    }, POLL_MS);
    return () => clearInterval(t);
  }, [running, dismissed, groupId]);

  useEffect(() => {
    const prev = prevState.current;
    const cur = generation?.state ?? null;
    prevState.current = cur;
    if (prev !== "running") return;
    if (cur === "idle") {
      toast("サマリを生成しました", "success");
      refreshShell();
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setReloadKey((k) => k + 1);
    } else if (cur === "failed") {
      toast(
        generation?.rate_limited
          ? "サマリの生成に失敗しました（AIの利用制限）"
          : "サマリの生成に失敗しました",
        "error",
      );
    }
  }, [generation, toast]);

  const generate = async () => {
    if (starting || running) return;
    setStarting(true);
    try {
      const state = await api.generateSummary(groupId);
      setDismissed(null);
      setGeneration(state);
      setSelected(null);
      scrollTop();
    } catch (e) {
      const err = e as { status?: number; message?: string };
      toast(
        err.status === 409
          ? (err.message ?? "対象期間に記事がありません")
          : "サマリの生成を開始できませんでした",
        "error",
      );
    } finally {
      setStarting(false);
    }
  };

  const changeTab = (key: string) => {
    if (key === activeTab) return;
    // 切り替え前のグループの表示・生成状態を引き継がない
    setTab(key);
    setSelected(null);
    setPreviewId(null);
    setDetail(null);
    setList([]);
    setGeneration(null);
    setDismissed(null);
    setLoaded(false);
    scrollTop();
  };

  // 「このサマリ以降の新着」を、対象フィードに絞った未読の記事一覧で開く
  const goNewSince = () => {
    const target = activeGroup
      ? groupFeeds(activeGroup, allFeeds)
      : otherFeeds(sgroups, allFeeds);
    saveSessionState(ARTICLES_FILTER_KEY, {
      unreadOnly: true,
      markedOnly: false,
      feed: sgroups.length ? newSinceFilter(activeGroup, target) : "all",
      period: "all",
      q: "",
    });
    router.push("/articles");
  };

  const select = (id: number) => {
    setSelected(id);
    setPreviewId(null);
    scrollTop();
    void api
      .getSummary(id)
      .then((d) => {
        setDetail(d);
        setSelected(d.is_latest ? null : d.id);
      })
      .catch(() => toast("サマリの取得に失敗しました", "error"));
  };

  const selectLatest = () => {
    const latest = list.find((s) => !isDeletedGroup(s));
    if (latest) select(latest.id);
  };

  const openSource = (s: SummarySource) => {
    // 狭い画面ではプレビューせず、記事画面へ遷移する
    if (!wide) {
      if (!s.is_read) {
        void api.setArticleRead(s.id, true).then(refreshShell, () => {});
      }
      router.push(`/articles/${s.id}?from=summary`);
      return;
    }
    setPreviewId((cur) => (cur === s.id ? null : s.id));
    revealSource(s.id);
  };

  // 取得できた元記事を既読にし、サマリ内の表示にも反映する
  const markSourceRead = (a: ArticleDetail) => {
    if (a.is_read) return;
    void api.setArticleRead(a.id, true).then(
      () => {
        refreshShell();
        setDetail(
          (d) =>
            d && {
              ...d,
              topics: d.topics.map((t) => ({
                ...t,
                sources: t.sources.map((s) =>
                  s.id === a.id ? { ...s, is_read: true } : s,
                ),
              })),
            },
        );
      },
      () => {},
    );
  };

  const dismiss = () => {
    setDismissed(generation?.job_id ?? null);
    setGeneration({ ...generation!, state: "idle" });
  };

  // 表示中のサマリが引用している元記事だけをプレビューする
  const previewOpen =
    wide &&
    previewId !== null &&
    !!detail?.topics.some((t) => t.sources.some((s) => s.id === previewId));

  const failed = generation?.state === "failed";
  const busy = running || starting;
  const noSummary = loaded && !loadError && !detail && !running;

  const generateButton = (cls: string) => (
    <button
      type="button"
      className={cls}
      disabled={busy}
      onClick={() => void generate()}
    >
      <GenerateIcon />
      今すぐサマリを生成
    </button>
  );

  const promptLink = (cls: string) => (
    <Link href="/summary-prompt" className={cls}>
      <SlidersIcon />
      プロンプト設定
    </Link>
  );

  return (
    <div className={`sum-page${previewOpen ? " has-pv" : ""}`}>
      <div className="sum-main">
        <div className="sum-head">
          <h1 className="page-title sum-title">サマリ</h1>
          {promptLink("sum-prompt-btn")}
          {generateButton("sum-gen-btn")}
        </div>
        <div className="sum-m-actions">
          {generateButton("sum-gen-btn-m")}
          {promptLink("sum-prompt-btn-m")}
        </div>

        {sgroups.length > 0 && (
          <div className="sum-tabs-row">
            <div className="sum-tabs-scroll">
              <div
                role="tablist"
                aria-label="サマリ用グループ"
                className="sum-tabs"
              >
                {[
                  ...sortedGroups.map((g) => [String(g.id), g.name]),
                  [OTHER_KEY, "その他"],
                ].map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    role="tab"
                    aria-selected={activeTab === k}
                    className={activeTab === k ? "is-on" : undefined}
                    onClick={() => changeTab(k)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <Link href="/feeds#dt-sg" className="sum-tabs-manage">
              グループを管理
            </Link>
          </div>
        )}

        {loadError && (
          <ApiErrorPanel
            onRetry={() => {
              setLoaded(false);
              keepRef.current = selected;
              setReloadKey((k) => k + 1);
            }}
          />
        )}
        {!loaded && <LoadingSkeleton />}

        {running && generation && (
          <div role="status" className="sum-progress">
            <div className="sum-progress-title">
              <span className="skel-spin" aria-hidden="true" />
              サマリを生成しています…
            </div>
            <p>
              {sgroups.length > 0 ? `「${tabName}」の` : ""}
              {generation.period_start
                ? `${new Date(generation.period_start).getMonth() + 1}月${new Date(generation.period_start).getDate()}日以降の`
                : ""}
              記事{" "}
              {generation.article_count != null
                ? `${generation.article_count}件を`
                : "を"}
              要約中です。数分かかる場合があります。画面を離れても処理は続きます。
            </p>
            <ol>
              {STEP_LABELS.map((label, i) => {
                const st =
                  i < generation.step - 1
                    ? "done"
                    : i === generation.step - 1
                      ? "active"
                      : "todo";
                return (
                  <li key={label} className={`sum-step is-${st}`}>
                    <span className="sum-step-mark">
                      {st === "done" ? "✓" : ""}
                    </span>
                    {label}
                    {st === "active" ? "…" : ""}
                  </li>
                );
              })}
            </ol>
          </div>
        )}

        {failed && generation && (
          <ErrorPanel
            compact
            title="サマリの生成に失敗しました"
            message={failureMessage(generation)}
            detail={`${generation.rate_limited ? "rate_limit_exceeded" : "failed"} · job #${generation.job_id}`}
            onRetry={() => void generate()}
          >
            <button type="button" className="err-panel-close" onClick={dismiss}>
              閉じる
            </button>
          </ErrorPanel>
        )}

        {noSummary && (
          <div className="sum-empty">
            <div className="sum-empty-title">まだサマリがありません</div>
            <p>
              {noFeeds
                ? "購読フィードを登録すると、定期実行のタイミングで過去の記事をもとにサマリが作成されます。"
                : "次回の定期実行を待つか、今すぐ生成できます。"}
            </p>
            <button
              type="button"
              className="sum-empty-btn"
              disabled={!noFeeds && busy}
              onClick={() =>
                noFeeds ? router.push("/feeds") : void generate()
              }
            >
              {noFeeds ? "フィードを登録する" : "今すぐサマリを生成"}
            </button>
          </div>
        )}

        {detail && (
          <article>
            {detail.is_latest && detail.new_since.count > 0 && (
              <button type="button" className="sum-since" onClick={goNewSince}>
                <span className="sum-since-dot" aria-hidden="true" />
                <span className="sum-since-text">
                  このサマリ以降の新着{" "}
                  <strong>{detail.new_since.count}件</strong>
                  （未読 {detail.new_since.unread_count}件）
                </span>
                <span className="sum-since-go">記事一覧へ →</span>
              </button>
            )}
            <div className="sum-tags">
              {sgroups.length > 0 && (
                <span
                  className="sum-tag sum-tag-group"
                  title="サマリ用グループ"
                >
                  <svg
                    aria-hidden="true"
                    width="12"
                    height="12"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinejoin="round"
                  >
                    <path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" />
                  </svg>
                  {detail.summary_group_name ?? "その他"}
                </span>
              )}
              <span className="sum-tag">{detail.kind}</span>
              {detail.is_latest && (
                <span className="sum-tag sum-tag-latest">最新</span>
              )}
              {!detail.is_latest && (
                <button
                  type="button"
                  className="sum-back-latest"
                  onClick={selectLatest}
                >
                  最新のサマリに戻る
                </button>
              )}
            </div>
            <h2 className="sum-period">{periodLabel(detail)}</h2>
            <div className="sum-stats">
              <span>生成 {shortDate(detail.created_at)}</span>
              <span>対象記事 {detail.article_count}件</span>
              <span>{detail.topic_count}トピック</span>
            </div>
            <p className="sum-lead">{detail.overview}</p>

            {detail.topics.map((t, i) => (
              <section key={i} className="sum-topic">
                <div className="sum-topic-head">
                  <span className="sum-topic-num">{p2(i + 1)}</span>
                  <h3>{t.title}</h3>
                </div>
                {t.summary
                  .split(/\n+/)
                  .filter(Boolean)
                  .map((para, j) => (
                    <p key={j} className="sum-para">
                      {para}
                    </p>
                  ))}
                <div className="sum-sources">
                  <div className="sum-sources-head">
                    元記事 {t.sources.length}件
                  </div>
                  {t.sources.map((s) => (
                    <div
                      key={s.id}
                      className={`sum-src${previewOpen && previewId === s.id ? " is-on" : ""}`}
                    >
                      <button
                        type="button"
                        className={`sum-src-open${s.is_read ? "" : " is-unread"}`}
                        data-src-id={s.id}
                        aria-expanded={previewOpen && previewId === s.id}
                        onClick={() => openSource(s)}
                      >
                        <span className="sum-src-dot" aria-hidden="true" />
                        <span className="sum-src-body">
                          <span className="sum-src-title">{s.title}</span>
                          <span className="sum-src-meta">
                            {s.feed_name}
                            {s.published_at
                              ? ` · ${shortDate(s.published_at)}`
                              : ""}
                          </span>
                        </span>
                      </button>
                      {s.url && (
                        <a
                          className="sum-src-ext"
                          href={s.url}
                          target="_blank"
                          rel="noopener"
                          aria-label="元記事を新しいタブで開く"
                          title="元記事を開く"
                        >
                          <svg
                            width="15"
                            height="15"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="1.8"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="M14 4h6v6M20 4l-9 9M18 14v6H4V6h6" />
                          </svg>
                        </a>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </article>
        )}
      </div>

      {previewOpen &&
        previewId !== null &&
        slot &&
        createPortal(
          <ArticlePreview
            id={previewId}
            onClose={() => setPreviewId(null)}
            onLoaded={markSourceRead}
          />,
          slot,
        )}

      {list.length > 0 && (
        <aside className="sum-side">
          <div className="sum-side-title">
            {sgroups.length > 0 ? `サマリ一覧（${tabName}）` : "サマリ一覧"}
          </div>
          <div className="sum-side-list">
            {list.map((s) => (
              <button
                key={s.id}
                type="button"
                className={`sum-side-item${detail?.id === s.id ? " is-on" : ""}`}
                onClick={() => select(s.id)}
              >
                <span className="sum-side-period">{periodShort(s)}</span>
                <span className="sum-side-meta">
                  {s.kind} · 生成 {shortDate(s.created_at)} · {s.article_count}
                  件
                </span>
                {isDeletedGroup(s) && (
                  <span
                    className="sum-side-from"
                    title={`削除したサマリ用グループ「${s.summary_group_name}」で生成`}
                  >
                    <svg
                      aria-hidden="true"
                      width="11"
                      height="11"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2.2"
                      strokeLinejoin="round"
                    >
                      <path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" />
                    </svg>
                    {s.summary_group_name}
                  </span>
                )}
              </button>
            ))}
          </div>
          {schedule && (
            <p className="sum-side-note">
              定期実行：{SCHEDULE_TEXT[schedule.interval]}
              <br />
              次回実行予定：{nextRunText(schedule.next_run_at)}
            </p>
          )}
        </aside>
      )}
    </div>
  );
}
