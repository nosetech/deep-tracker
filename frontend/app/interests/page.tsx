"use client";

import { useRouter, useSearchParams } from "next/navigation";
import {
  Suspense,
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { SHELL_REFRESH_EVENT } from "@/components/AppShell";
import { useToast } from "@/components/Toast";
import { ApiErrorPanel } from "@/components/states";
import { ApiError, api } from "@/lib/api/client";
import type {
  FeedbackItem,
  FeedbackList,
  FeedbackValue,
  Interest,
} from "@/lib/api/types";
import { formatShort } from "@/lib/format";
import {
  INTEREST_MAX_COUNT,
  INTEREST_MAX_LENGTH,
  interestError,
  interestLength,
} from "@/lib/interests";
import { FeedbackRow, feedbackTitle } from "./_components/FeedbackRow";

const FB_PAGE = 10;
const SKELETON_WIDTHS = ["72%", "58%", "84%", "64%"];
const EXAMPLES = [
  "AWSのサーバーレス関連のアップデート",
  "Kubernetes の運用自動化とコスト最適化",
  "PostgreSQL の新機能とパフォーマンス改善",
];

const SAVE_FAILED =
  "興味情報を保存できませんでした。時間をおいて再試行してください。";
const DELETE_FAILED =
  "興味情報を削除できませんでした。時間をおいて再試行してください。";
const UNDO_FAILED =
  "フィードバックを取り消せませんでした。時間をおいて再試行してください。";

// 入力欄の下に出す検証エラー（それ以外の失敗はトーストで知らせる）
const INPUT_ERROR_CODES = new Set([
  "invalid_text",
  "text_too_long",
  "duplicate_interest",
  "interest_limit",
]);

type Tab = "interests" | "feedback";
type FbFilter = "all" | FeedbackValue;

type Modal =
  | { type: "edit"; interest: Interest; text: string; err: string }
  | { type: "delete"; interest: Interest };

function inputError(err: unknown): string | null {
  return err instanceof ApiError && err.code && INPUT_ERROR_CODES.has(err.code)
    ? err.message
    : null;
}

function verdictLabel(v: FeedbackValue): string {
  return v === "interested" ? "興味あり" : "興味なし";
}

// トーストに入れるタイトルは28文字を超える分を「…」で省く
function shortTitle(title: string): string {
  const chars = Array.from(title);
  return chars.length > 28 ? `${chars.slice(0, 27).join("")}…` : title;
}

function Spinner() {
  return <span className="skel-spin" aria-hidden="true" />;
}

function ErrorIcon() {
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
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7.5v5.5M12 16.5v.01" />
    </svg>
  );
}

function IntSkeleton({ label }: { label: string }) {
  return (
    <div className="int-skel" aria-busy="true">
      <div className="skel-head">
        <Spinner />
        <span>{label}</span>
      </div>
      <div className="int-skel-box" />
      {SKELETON_WIDTHS.map((w, i) => (
        <div key={i} className="int-skel-row">
          <div className="int-skel-bar" style={{ width: w }} />
          <div className="int-skel-bar int-skel-meta" />
        </div>
      ))}
    </div>
  );
}

function InterestsPage() {
  const toast = useToast();
  const router = useRouter();
  const searchParams = useSearchParams();
  const [tab, setTab] = useState<Tab>(
    searchParams.get("tab") === "feedback" ? "feedback" : "interests",
  );

  const [interests, setInterests] = useState<Interest[] | null>(null);
  const [fb, setFb] = useState<FeedbackList | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [retrying, setRetrying] = useState(false);

  const [draft, setDraft] = useState("");
  const [addErr, setAddErr] = useState("");
  const [addBusy, setAddBusy] = useState(false);
  const draftRef = useRef<HTMLTextAreaElement | null>(null);

  const [menu, setMenu] = useState<number | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const [modal, setModal] = useState<Modal | null>(null);
  const [modalBusy, setModalBusy] = useState(false);

  const [filter, setFilter] = useState<FbFilter>("all");
  // 非同期の応答が返ったときに、絞り込みが切り替わっていないかを確かめるための最新値
  const filterRef = useRef<FbFilter>("all");
  const [moreBusy, setMoreBusy] = useState(false);
  const [undoBusy, setUndoBusy] = useState<number | null>(null);

  const fetchFeedbacks = useCallback(
    (f: FbFilter, perPage = FB_PAGE, page = 1) =>
      api.listFeedbacks({
        value: f === "all" ? undefined : f,
        page,
        per_page: Math.min(100, perPage),
      }),
    [],
  );

  const load = useCallback(async () => {
    setInterests(null);
    setFb(null);
    setLoadError(null);
    try {
      const [is, list] = await Promise.all([
        api.listInterests(),
        fetchFeedbacks("all"),
      ]);
      setInterests(is);
      setFb(list);
      filterRef.current = "all";
      setFilter("all");
    } catch (e) {
      setLoadError(e);
    }
  }, [fetchFeedbacks]);

  useEffect(() => {
    // 画面を開くたびにAPIから取得する
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // メニューの外側クリック・Escで閉じる
  useEffect(() => {
    if (menu === null) return;
    const onDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenu(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenu(null);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menu]);

  const retry = async () => {
    setRetrying(true);
    await load();
    setRetrying(false);
  };

  const changeTab = (t: Tab) => {
    setTab(t);
    setMenu(null);
    // 記事詳細から戻ったときに同じタブを開けるよう、URLにも残す
    router.replace(
      t === "feedback" ? "/interests?tab=feedback" : "/interests",
      {
        scroll: false,
      },
    );
  };

  // ---- 興味情報 ----

  const addInterest = async (e: FormEvent) => {
    e.preventDefault();
    if (addBusy || !interests) return;
    const err = interestError(draft, interests);
    if (err) {
      setAddErr(err);
      return;
    }
    setAddBusy(true);
    setAddErr("");
    try {
      const created = await api.createInterest(draft.trim());
      setInterests((is) => [...(is ?? []), created]);
      setDraft("");
      toast("興味情報を追加しました", "success");
    } catch (err) {
      const message = inputError(err);
      if (message) setAddErr(message);
      else toast(SAVE_FAILED, "error");
    } finally {
      setAddBusy(false);
    }
  };

  const submitModal = async () => {
    if (!modal || modalBusy || !interests) return;
    if (modal.type === "edit") {
      const err = interestError(modal.text, interests, modal.interest.id);
      if (err) {
        setModal({ ...modal, err });
        return;
      }
      setModalBusy(true);
      try {
        const updated = await api.updateInterest(
          modal.interest.id,
          modal.text.trim(),
        );
        setInterests(
          (is) => is?.map((x) => (x.id === updated.id ? updated : x)) ?? is,
        );
        setModal(null);
        toast("興味情報を更新しました", "success");
      } catch (err) {
        const message = inputError(err);
        if (message) setModal({ ...modal, err: message });
        else toast(SAVE_FAILED, "error");
      } finally {
        setModalBusy(false);
      }
      return;
    }
    setModalBusy(true);
    try {
      await api.deleteInterest(modal.interest.id);
      setInterests((is) => is?.filter((x) => x.id !== modal.interest.id) ?? is);
      setModal(null);
      toast("興味情報を削除しました", "success");
    } catch (err) {
      // すでに削除済みなら一覧から消すだけ
      if (err instanceof ApiError && err.status === 404) {
        setInterests(
          (is) => is?.filter((x) => x.id !== modal.interest.id) ?? is,
        );
        setModal(null);
      } else {
        toast(DELETE_FAILED, "error");
      }
    } finally {
      setModalBusy(false);
    }
  };

  // ---- フィードバック履歴 ----

  const changeFilter = async (f: FbFilter) => {
    if (f === filter) return;
    filterRef.current = f;
    setFilter(f);
    try {
      const list = await fetchFeedbacks(f);
      if (filterRef.current === f) setFb(list);
    } catch {
      toast("フィードバック履歴を読み込めませんでした", "error");
    }
  };

  const loadMore = async () => {
    if (!fb || moreBusy) return;
    setMoreBusy(true);
    try {
      // 取り消しで件数がずれていても取りこぼさないよう、表示中の末尾を含むページから取得して重複を除く
      const page = Math.floor(fb.items.length / FB_PAGE) + 1;
      const f = filterRef.current;
      const next = await fetchFeedbacks(f, FB_PAGE, page);
      if (filterRef.current !== f) return;
      setFb((cur) => {
        if (!cur) return next;
        const seen = new Set(cur.items.map((x) => x.id));
        return {
          ...next,
          items: [...cur.items, ...next.items.filter((x) => !seen.has(x.id))],
        };
      });
    } catch {
      toast("フィードバック履歴を読み込めませんでした", "error");
    } finally {
      setMoreBusy(false);
    }
  };

  // 表示中の件数を保ったまま取り直す（元に戻したあとなど）
  const reloadFeedbacks = async (count: number) => {
    const f = filterRef.current;
    try {
      const list = await fetchFeedbacks(f, Math.max(FB_PAGE, count));
      if (filterRef.current === f) setFb(list);
    } catch {
      toast("フィードバック履歴を読み込めませんでした", "error");
    }
  };

  const undoFeedback = async (item: FeedbackItem) => {
    if (undoBusy !== null) return;
    setUndoBusy(item.id);
    try {
      const removed = await api.deleteFeedback(item.id);
      const shown = fb?.items.length ?? FB_PAGE;
      setFb((cur) => {
        if (!cur) return cur;
        const key = item.value;
        return {
          ...cur,
          items: cur.items.filter((x) => x.id !== item.id),
          total: cur.total - 1,
          counts: {
            ...cur.counts,
            all: cur.counts.all - 1,
            [key]: cur.counts[key] - 1,
          },
        };
      });
      toast(
        `「${shortTitle(feedbackTitle(item))}」の「${verdictLabel(item.value)}」を取り消しました`,
        "info",
        {
          label: "元に戻す",
          onClick: async () => {
            try {
              await api.restoreFeedback(removed);
              await reloadFeedbacks(shown);
            } catch (err) {
              toast(
                err instanceof ApiError && err.code === "feedback_exists"
                  ? "この記事にはすでに別のフィードバックがあるため、元に戻せませんでした。"
                  : "フィードバックを元に戻せませんでした。時間をおいて再試行してください。",
                "error",
              );
            }
          },
        },
      );
    } catch (err) {
      // すでに取り消し済みなら一覧を取り直す
      if (err instanceof ApiError && err.status === 404) {
        await reloadFeedbacks(fb?.items.length ?? FB_PAGE);
      } else {
        toast(UNDO_FAILED, "error");
      }
    } finally {
      setUndoBusy(null);
    }
  };

  const openArticle = (articleId: number) => {
    // 記事一覧から開いたときと同じく既読にする（失敗しても記事は開く）
    void api
      .setArticleRead(articleId, true)
      .then(() => window.dispatchEvent(new Event(SHELL_REFRESH_EVENT)))
      .catch(() => {});
    router.push(`/articles/${articleId}?from=interest`);
  };

  // ---- 描画 ----

  const loading = !loadError && (!interests || !fb);
  const draftLen = interestLength(draft);
  const counts = fb?.counts;
  const tabs: [Tab, string][] = [
    ["interests", `興味情報（${interests?.length ?? 0}）`],
    ["feedback", `フィードバック履歴（${counts?.all ?? 0}）`],
  ];
  const segs: [FbFilter, string][] = [
    ["all", `すべて（${counts?.all ?? 0}）`],
    ["interested", `興味あり（${counts?.interested ?? 0}）`],
    ["not_interested", `興味なし（${counts?.not_interested ?? 0}）`],
  ];
  const fbRest = fb ? Math.max(0, fb.total - fb.items.length) : 0;

  const modalLen = modal?.type === "edit" ? interestLength(modal.text) : 0;

  return (
    <div className="int-page">
      <h1 className="page-title int-title">興味情報</h1>
      <p className="int-lead">
        登録したキーワードやトピックと、記事に付けた「興味あり／興味なし」は、AIがサマリを要約したり記事をおすすめしたりするときの参考にします。
      </p>
      <div
        role="tablist"
        aria-label="興味情報の表示切り替え"
        className="int-tabs"
      >
        {tabs.map(([k, label]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={tab === k}
            className={tab === k ? "is-on" : undefined}
            onClick={() => changeTab(k)}
          >
            {label}
          </button>
        ))}
      </div>

      {loadError !== null && (
        <ApiErrorPanel
          onRetry={() => void retry()}
          retrying={retrying}
          error={loadError}
        />
      )}

      {loading && (
        <IntSkeleton
          label={
            tab === "feedback"
              ? "フィードバック履歴を読み込み中…"
              : "興味情報を読み込み中…"
          }
        />
      )}

      {!loading && interests && tab === "interests" && (
        <>
          <form className="int-add" onSubmit={addInterest}>
            <label htmlFor="dt-int-add" className="int-add-label">
              興味情報を追加
            </label>
            <textarea
              id="dt-int-add"
              ref={draftRef}
              rows={3}
              className="int-textarea"
              value={draft}
              aria-invalid={addErr ? true : undefined}
              aria-describedby="dt-int-hint"
              placeholder="例: AWSのサーバーレス関連のアップデート"
              style={{ borderColor: addErr ? "var(--err)" : undefined }}
              onChange={(e) => {
                setDraft(e.target.value);
                setAddErr("");
              }}
            />
            {addErr && (
              <div role="alert" className="int-err">
                <ErrorIcon />
                <span>{addErr}</span>
              </div>
            )}
            <div className="int-add-foot">
              <div id="dt-int-hint" className="int-add-hint">
                キーワードやトピックを自由に書けます。改行もそのまま保存されます。
                <span
                  className="int-count"
                  style={{
                    color:
                      draftLen > INTEREST_MAX_LENGTH ? "var(--err)" : undefined,
                  }}
                >
                  （{draftLen} / {INTEREST_MAX_LENGTH}文字）
                </span>
              </div>
              <button
                type="submit"
                className="btn-primary int-add-btn"
                disabled={addBusy}
              >
                {addBusy ? "追加中…" : "追加"}
              </button>
            </div>
          </form>

          <div className="feed-list-head">
            <h2>登録済み</h2>
            <span className="int-num">
              {interests.length}件 · 上限 {INTEREST_MAX_COUNT}件
            </span>
          </div>

          {interests.length === 0 && (
            <div className="int-empty">
              <div className="int-empty-title">興味情報はまだありません</div>
              <p>
                追いかけたい技術や製品、仕事で関わっている分野を、ふだんの言葉で書いてください。例を押すと追加欄に入ります。
              </p>
              <div className="int-examples">
                {EXAMPLES.map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => {
                      setDraft(t);
                      setAddErr("");
                      draftRef.current?.focus();
                    }}
                  >
                    例:「{t}」
                  </button>
                ))}
              </div>
              <div>
                <button
                  type="button"
                  className="int-focus-link"
                  onClick={() => draftRef.current?.focus()}
                >
                  ↑ 追加欄に入力する
                </button>
              </div>
            </div>
          )}

          {interests.length > 0 && (
            <div className="int-list">
              {interests.map((it) => (
                <div key={it.id} className="int-row">
                  <div className="int-row-body">
                    <div className="int-row-text">{it.text}</div>
                    <div className="int-row-meta">
                      更新 {formatShort(it.updated_at)}
                    </div>
                  </div>
                  <div
                    className="int-row-menu"
                    ref={menu === it.id ? menuRef : undefined}
                  >
                    <button
                      type="button"
                      className="btn-outline btn-icon"
                      aria-label="この興味情報の操作"
                      aria-expanded={menu === it.id}
                      onClick={() =>
                        setMenu((m) => (m === it.id ? null : it.id))
                      }
                    >
                      <svg
                        aria-hidden="true"
                        width="16"
                        height="16"
                        viewBox="0 0 24 24"
                        fill="currentColor"
                      >
                        <circle cx="5" cy="12" r="1.7" />
                        <circle cx="12" cy="12" r="1.7" />
                        <circle cx="19" cy="12" r="1.7" />
                      </svg>
                    </button>
                    {menu === it.id && (
                      <div role="menu" className="feed-menu int-menu">
                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setMenu(null);
                            setModal({
                              type: "edit",
                              interest: it,
                              text: it.text,
                              err: "",
                            });
                          }}
                        >
                          編集…
                        </button>
                        <div className="feed-menu-sep" />
                        <button
                          type="button"
                          role="menuitem"
                          className="is-danger"
                          onClick={() => {
                            setMenu(null);
                            setModal({ type: "delete", interest: it });
                          }}
                        >
                          削除…
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </>
      )}

      {!loading && fb && tab === "feedback" && (
        <>
          {fb.counts.all === 0 && (
            <div className="int-empty int-empty-center">
              <div className="int-empty-title">フィードバック履歴</div>
              <p>
                まだフィードバックはありません。記事詳細の「興味あり／興味なし」で記録できます。
              </p>
              <button
                type="button"
                className="int-empty-btn"
                onClick={() => router.push("/articles")}
              >
                記事一覧を開く
              </button>
            </div>
          )}
          {fb.counts.all > 0 && (
            <>
              <div className="fb-head">
                <div
                  role="tablist"
                  aria-label="判定で絞り込み"
                  className="fb-seg"
                >
                  {segs.map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      role="tab"
                      aria-selected={filter === k}
                      className={filter === k ? "is-on" : undefined}
                      onClick={() => void changeFilter(k)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {fb.total > 0 && (
                  <span className="int-num">
                    新しい順 · {fb.total}件中 {fb.items.length}件を表示
                  </span>
                )}
              </div>
              {fb.items.length === 0 && (
                <div className="fb-filter-empty">
                  この条件のフィードバックはありません
                </div>
              )}
              {fb.items.map((item) => (
                <FeedbackRow
                  key={item.id}
                  item={item}
                  busy={undoBusy === item.id}
                  onOpen={openArticle}
                  onUndo={() => void undoFeedback(item)}
                />
              ))}
              {fbRest > 0 && (
                <div className="fb-more">
                  <button
                    type="button"
                    disabled={moreBusy}
                    onClick={() => void loadMore()}
                  >
                    {moreBusy && <Spinner />}
                    {moreBusy
                      ? "読み込み中…"
                      : `さらに読み込む（残り ${fbRest}件）`}
                  </button>
                </div>
              )}
            </>
          )}
        </>
      )}

      {modal && (
        <div
          className="modal-backdrop"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget && !modalBusy) setModal(null);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="dt-modal-t"
            className="modal"
          >
            <h2 id="dt-modal-t">
              {modal.type === "edit"
                ? "興味情報を編集"
                : "興味情報を削除しますか？"}
            </h2>
            {modal.type === "delete" && (
              <div className="int-del">
                <p className="modal-text">
                  次の興味情報を削除します。この操作は取り消せません。
                </p>
                <div className="int-del-text">{modal.interest.text}</div>
              </div>
            )}
            {modal.type === "edit" && (
              <div className="modal-field">
                <label htmlFor="dt-int-edit" className="int-edit-label">
                  内容
                </label>
                <textarea
                  id="dt-int-edit"
                  rows={5}
                  className="int-textarea int-edit-text"
                  value={modal.text}
                  aria-invalid={modal.err ? true : undefined}
                  style={{ borderColor: modal.err ? "var(--err)" : undefined }}
                  onChange={(e) =>
                    setModal({ ...modal, text: e.target.value, err: "" })
                  }
                />
                <div
                  className="int-edit-count"
                  style={{
                    color:
                      modalLen > INTEREST_MAX_LENGTH ? "var(--err)" : undefined,
                  }}
                >
                  {modalLen} / {INTEREST_MAX_LENGTH}文字
                </div>
                {modal.err && (
                  <div role="alert" className="modal-field-err">
                    <span>{modal.err}</span>
                  </div>
                )}
              </div>
            )}
            <div className="modal-actions">
              <button
                type="button"
                className="btn-cancel"
                disabled={modalBusy}
                onClick={() => setModal(null)}
              >
                キャンセル
              </button>
              <button
                type="button"
                className="btn-ok"
                style={{
                  background:
                    modal.type === "delete" ? "var(--err)" : "var(--ac)",
                  color: modal.type === "delete" ? "#fff" : "var(--onAc)",
                }}
                disabled={modalBusy}
                onClick={() => void submitModal()}
              >
                {modal.type === "delete"
                  ? modalBusy
                    ? "削除中…"
                    : "削除する"
                  : modalBusy
                    ? "保存中…"
                    : "保存"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default function Page() {
  // useSearchParams を使うため、静的生成時は Suspense の内側で描画する
  return (
    <Suspense>
      <InterestsPage />
    </Suspense>
  );
}
