"use client";

import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { ApiError, api } from "@/lib/api/client";
import type { Investigation } from "@/lib/api/types";
import {
  INSTRUCTION_MAX,
  checkInstruction,
  checkIssue,
  checkRevise,
  composeRevision,
  failureView,
  formatElapsed,
  mdBlocks,
  safeIssueUrl,
  stepForOpen,
  type FailKind,
  type FailPhase,
  type Step,
} from "@/lib/investigation";
import { useToast } from "@/components/Toast";

export const InvestigateIcon = ({ size = 13 }: { size?: number }) => (
  <svg
    aria-hidden="true"
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
  >
    <circle cx="10.5" cy="10.5" r="6.5" />
    <path d="M15.5 15.5L20 20" />
    <path d="M8 10.5h5M10.5 8v5" />
  </svg>
);

const ExternalIcon = () => (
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
);

const AlertIcon = ({ size = 16 }: { size?: number }) => (
  <svg
    aria-hidden="true"
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
  >
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7.5v5.5M12 16.5v.01" />
  </svg>
);

/** 調査の対象にする記事（ダイアログの先頭に表示する） */
export type InvestigationTarget = {
  id: number;
  title: string;
  feedName: string;
};

type Cfg =
  | { status: "loading" }
  | { status: "ready"; repo: string | null; enabled: boolean };

type State = {
  target: InvestigationTarget;
  step: Step;
  /** 調査内容 */
  prompt: string;
  err: string;
  /** 計画（案）の行。承認・破棄の対象 */
  id: number | null;
  title: string;
  body: string;
  tab: "edit" | "preview";
  titleErr: string;
  bodyErr: string;
  revise: string;
  reviseErr: string;
  /** 作り直し中の修正の指示 */
  reviseActive: string | null;
  failPhase: FailPhase;
  failKind: FailKind;
  failError: string | null;
  issueNo: number | null;
  issueUrl: string | null;
  elapsed: number;
};

const initial = (target: InvestigationTarget): State => ({
  target,
  step: "input",
  prompt: "",
  err: "",
  id: null,
  title: "",
  body: "",
  tab: "edit",
  titleErr: "",
  bodyErr: "",
  revise: "",
  reviseErr: "",
  reviseActive: null,
  failPhase: "plan",
  failKind: "error",
  failError: null,
  issueNo: null,
  issueUrl: null,
  elapsed: 0,
});

function isAbort(e: unknown): boolean {
  return e instanceof DOMException && e.name === "AbortError";
}

/** 通信エラーなどの文言 */
function errorText(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  return "バックエンドに接続できませんでした。";
}

export type InvestigationDialogApi = {
  open: (target: InvestigationTarget, reopen?: Investigation) => void;
  dialog: ReactNode;
};

/**
 * 調査指示のダイアログ。ページごとに1つ置く。
 * 計画作成は完了まで待つ長いリクエストで、閉じる・画面遷移（アンマウント）で接続を切って中断する。
 * onChanged は調査指示の行が増減・変化したとき（一覧のバッジ・履歴の再取得用）に呼ぶ。
 */
export function useInvestigationDialog(
  onChanged?: () => void,
): InvestigationDialogApi {
  const toast = useToast();
  const [s, setS] = useState<State | null>(null);
  const [cfg, setCfg] = useState<Cfg>({ status: "loading" });
  const sRef = useRef<State | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const onChangedRef = useRef(onChanged);
  useEffect(() => {
    onChangedRef.current = onChanged;
  });
  const titleId = useId();

  const set = useCallback((next: State | null) => {
    sRef.current = next;
    setS(next);
  }, []);
  const patch = useCallback(
    (p: Partial<State>) => {
      if (sRef.current) set({ ...sRef.current, ...p });
    },
    [set],
  );

  const cancelPlanning = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  // 画面遷移（アンマウント）で計画作成を中断する
  useEffect(() => cancelPlanning, [cancelPlanning]);

  // 経過時間
  const planning = s?.step === "planning";
  useEffect(() => {
    if (!planning) return;
    const t = setInterval(
      () => sRef.current && patch({ elapsed: sRef.current.elapsed + 1 }),
      1000,
    );
    return () => clearInterval(t);
  }, [planning, patch]);

  const open = useCallback(
    (target: InvestigationTarget, reopen?: Investigation) => {
      cancelPlanning();
      const base = initial(target);
      if (reopen) {
        const { step, failPhase } = stepForOpen(reopen);
        const limit = reopen.rate_limited;
        set({
          ...base,
          step,
          prompt: reopen.instruction,
          id: reopen.id,
          title: reopen.draft_title ?? "",
          body: reopen.draft_body ?? "",
          failPhase,
          failKind: limit ? "limit" : "error",
          failError: reopen.error,
          issueNo: reopen.issue_number,
          issueUrl: reopen.issue_url,
        });
      } else {
        set(base);
      }
      setCfg({ status: "loading" });
      api
        .getConfig()
        .then((c) => {
          setCfg({
            status: "ready",
            enabled: c.investigation_enabled,
            repo: c.investigation_repository,
          });
          const cur = sRef.current;
          if (cur && cur.target.id === target.id && cur.step === "input") {
            if (!c.investigation_enabled) patch({ step: "disabled" });
            else if (!c.investigation_repository) patch({ step: "norepo" });
          }
        })
        .catch(() => {
          setCfg({ status: "ready", enabled: true, repo: null });
        });
    },
    [cancelPlanning, patch, set],
  );

  const close = useCallback(() => {
    const cur = sRef.current;
    if (!cur || cur.step === "creating") return;
    if (cur.step === "planning") {
      cancelPlanning();
      toast(
        cur.reviseActive
          ? "案の作り直しをキャンセルしました"
          : "計画の作成をキャンセルしました",
      );
    }
    set(null);
    onChangedRef.current?.();
  }, [cancelPlanning, set, toast]);

  // Esc で閉じる
  const hasDialog = s !== null;
  useEffect(() => {
    if (!hasDialog) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [hasDialog, close]);

  /** 計画作成。revise があれば現在の案を作り直す（古い行は成功後に破棄） */
  const startPlan = useCallback(
    async (revise?: string) => {
      const cur = sRef.current;
      if (!cur || cur.step === "planning" || cur.step === "creating") return;
      const rv = revise?.trim() ?? "";
      const err = rv ? checkRevise(rv) : checkInstruction(cur.prompt);
      if (err) {
        if (rv) patch({ reviseErr: err });
        else patch({ err });
        return;
      }
      const instruction = rv
        ? composeRevision(cur.prompt, rv)
        : cur.prompt.trim();
      const prev = { id: cur.id, title: cur.title, body: cur.body };
      // 失敗した計画の再試行・やり直しでは、古い行を整理して履歴に残さない
      if (!rv && cur.id !== null) {
        api.deleteInvestigation(cur.id).catch(() => {});
        patch({ id: null });
      }
      const ctl = new AbortController();
      abortRef.current = ctl;
      patch({
        step: "planning",
        err: "",
        reviseErr: "",
        elapsed: 0,
        reviseActive: rv || null,
      });
      const targetId = cur.target.id;
      // 中断・失敗のとき、作り直し中なら元の案の確認へ戻す
      const backToReview = () =>
        patch({
          step: "review",
          id: prev.id,
          title: prev.title,
          body: prev.body,
          revise: rv,
          reviseActive: null,
        });
      try {
        const inv = await api.createInvestigation(
          targetId,
          instruction,
          ctl.signal,
        );
        if (abortRef.current !== ctl) return;
        abortRef.current = null;
        onChangedRef.current?.();
        if (inv.status === "drafted") {
          // 作り直しが成功したら、古い案の行は破棄する
          if (prev.id !== null) {
            api.deleteInvestigation(prev.id).catch(() => {});
          }
          patch({
            step: "review",
            id: inv.id,
            title: inv.draft_title ?? "",
            body: inv.draft_body ?? "",
            tab: "edit",
            revise: "",
            reviseActive: null,
            titleErr: "",
            bodyErr: "",
          });
          return;
        }
        if (inv.status === "cancelled") {
          if (rv) backToReview();
          else patch({ step: "cancelled", id: null });
          return;
        }
        // 失敗。作り直しなら元の案を残すため、新しい失敗の行は整理する
        const kind: FailKind = inv.rate_limited ? "limit" : "error";
        toast(
          kind === "limit"
            ? "issue の案を作成できませんでした（AIの利用制限）"
            : "issue の案を作成できませんでした",
          "error",
        );
        if (rv) api.deleteInvestigation(inv.id).catch(() => {});
        patch({
          step: "failed",
          failPhase: "plan",
          failKind: kind,
          failError: inv.error,
          id: rv ? prev.id : inv.id,
          reviseActive: rv || null,
          revise: rv,
        });
        if (rv) patch({ title: prev.title, body: prev.body });
      } catch (e) {
        if (abortRef.current !== ctl) return;
        abortRef.current = null;
        if (isAbort(e)) return;
        onChangedRef.current?.();
        toast("issue の案を作成できませんでした", "error");
        patch({
          step: "failed",
          failPhase: "plan",
          failKind: "error",
          failError: errorText(e),
          id: rv ? prev.id : null,
          reviseActive: rv || null,
          revise: rv,
        });
        if (rv) patch({ title: prev.title, body: prev.body });
      }
    },
    [patch, toast],
  );

  /** 「キャンセル」ボタン（計画作成中）。接続を切るとバックエンドが中断する */
  const cancelClick = useCallback(() => {
    const cur = sRef.current;
    if (!cur) return;
    cancelPlanning();
    if (cur.reviseActive) {
      patch({
        step: "review",
        revise: cur.reviseActive,
        reviseActive: null,
      });
    } else {
      patch({ step: "cancelled", id: null });
    }
    onChangedRef.current?.();
  }, [cancelPlanning, patch]);

  const discard = useCallback(async () => {
    const cur = sRef.current;
    if (!cur) return;
    if (cur.id !== null) {
      try {
        await api.deleteInvestigation(cur.id);
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) {
          toast(`案を破棄できませんでした（${errorText(e)}）`, "error");
          return;
        }
      }
    }
    set(null);
    onChangedRef.current?.();
    toast("issue の案を破棄しました");
  }, [set, toast]);

  const approve = useCallback(async () => {
    const cur = sRef.current;
    if (!cur || cur.id === null || cur.step === "creating") return;
    const e = checkIssue(cur.title, cur.body);
    if (e.title || e.body) {
      patch({
        titleErr: e.title,
        bodyErr: e.body,
        tab: e.body ? "edit" : cur.tab,
      });
      return;
    }
    patch({ step: "creating", titleErr: "", bodyErr: "" });
    const fail = (error: string | null) => {
      toast("issue を作成できませんでした", "error");
      patch({
        step: "failed",
        failPhase: "create",
        failKind: "error",
        failError: error,
      });
    };
    try {
      const inv = await api.approveInvestigation(
        cur.id,
        cur.title.trim(),
        cur.body.trim(),
      );
      onChangedRef.current?.();
      if (inv.status === "created") {
        patch({
          step: "done",
          issueNo: inv.issue_number,
          issueUrl: inv.issue_url,
        });
        const url = safeIssueUrl(inv.issue_url);
        toast(
          `issue #${inv.issue_number} を作成しました`,
          "success",
          url
            ? {
                label: "開く",
                onClick: () => window.open(url, "_blank", "noopener"),
              }
            : undefined,
        );
      } else {
        fail(inv.error);
      }
    } catch (err) {
      fail(errorText(err));
    }
  }, [patch, toast]);

  let dialog: ReactNode = null;
  if (s) {
    const repo = cfg.status === "ready" ? cfg.repo : null;
    dialog = (
      <DialogView
        s={s}
        titleId={titleId}
        repo={repo}
        cfgLoading={cfg.status === "loading"}
        patch={patch}
        onClose={close}
        onStartPlan={() => void startPlan()}
        onRevise={() => void startPlan(s.revise)}
        onCancel={cancelClick}
        onDiscard={() => void discard()}
        onApprove={() => void approve()}
        onNew={() => open(s.target)}
        onRetryFailed={() => {
          if (s.failPhase === "create") void approve();
          else if (s.reviseActive) void startPlan(s.reviseActive);
          else void startPlan();
        }}
      />
    );
  }
  return { open, dialog };
}

type ViewProps = {
  s: State;
  titleId: string;
  repo: string | null;
  cfgLoading: boolean;
  patch: (p: Partial<State>) => void;
  onClose: () => void;
  onStartPlan: () => void;
  onRevise: () => void;
  onCancel: () => void;
  onDiscard: () => void;
  onApprove: () => void;
  onNew: () => void;
  onRetryFailed: () => void;
};

function Spinner() {
  return <span className="skel-spin" aria-hidden="true" />;
}

function RepoLine({ repo }: { repo: string | null }) {
  return (
    <div className="inv-repo">
      <span>投稿先リポジトリ</span>
      <span className="inv-repo-name">
        <svg
          aria-hidden="true"
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinejoin="round"
        >
          <path d="M5 4.5h11a2 2 0 0 1 2 2V19H7a2 2 0 0 1-2-2z" />
          <path d="M5 17a2 2 0 0 1 2-2h11" />
        </svg>
        {repo ?? "—"}
      </span>
    </div>
  );
}

type Action = {
  label: string;
  onClick: () => void;
  primary?: boolean;
  disabled?: boolean;
  busy?: boolean;
  left?: boolean;
};

function DialogView(p: ViewProps) {
  const { s, titleId, repo, patch } = p;
  const dialogRef = useRef<HTMLDivElement>(null);

  // 開いたらダイアログへフォーカスし、閉じたら呼び出し元へ戻す。背景のスクロールは止める
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    dialogRef.current?.focus();
    const main = document.querySelector<HTMLElement>(".main");
    const overflow = main?.style.overflow ?? "";
    if (main) main.style.overflow = "hidden";
    return () => {
      if (main) main.style.overflow = overflow;
      prev?.focus?.();
    };
  }, []);

  // Tab でダイアログの外へ出ないようにする
  const trapTab = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Tab" || !dialogRef.current) return;
    const items = Array.from(
      dialogRef.current.querySelectorAll<HTMLElement>(
        "button:not(:disabled), a[href], input:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex='-1'])",
      ),
    );
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || active === dialogRef.current)) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && active === last) {
      e.preventDefault();
      first.focus();
    }
  };
  const step = s.step;
  const reviewing = step === "review" || step === "creating";
  const heading =
    reviewing || (step === "failed" && s.failPhase === "create")
      ? "issue の案を確認"
      : "調査指示";
  const hideArticle =
    step === "disabled" || step === "norepo" || step === "done";
  const len = s.prompt.length;

  let actions: Action[] = [];
  if (step === "input")
    actions = [
      { label: "キャンセル", onClick: p.onClose },
      {
        label: "計画作成",
        onClick: p.onStartPlan,
        primary: true,
        disabled: p.cfgLoading,
      },
    ];
  if (step === "planning")
    actions = [{ label: "キャンセル", onClick: p.onCancel }];
  if (step === "review")
    actions = [
      { label: "破棄", onClick: p.onDiscard, left: true },
      { label: "承認してissueを作成", onClick: p.onApprove, primary: true },
    ];
  if (step === "creating")
    actions = [
      { label: "破棄", onClick: () => {}, left: true, disabled: true },
      {
        label: "issue を作成中…",
        onClick: () => {},
        primary: true,
        disabled: true,
        busy: true,
      },
    ];
  if (step === "done")
    actions = [
      { label: "新しい調査指示", onClick: p.onNew },
      { label: "閉じる", onClick: p.onClose, primary: true },
    ];
  if (step === "failed")
    actions =
      s.failPhase === "create"
        ? [
            {
              label: "案の確認に戻る",
              onClick: () => patch({ step: "review" }),
            },
            { label: "再試行", onClick: p.onRetryFailed, primary: true },
          ]
        : s.reviseActive
          ? [
              {
                label: "案の確認に戻る",
                onClick: () =>
                  patch({
                    step: "review",
                    revise: s.reviseActive ?? "",
                    reviseActive: null,
                  }),
              },
              { label: "再試行", onClick: p.onRetryFailed, primary: true },
            ]
          : [
              { label: "入力に戻る", onClick: () => patch({ step: "input" }) },
              { label: "再試行", onClick: p.onRetryFailed, primary: true },
            ];
  if (step === "cancelled")
    actions = [
      { label: "閉じる", onClick: p.onClose },
      {
        label: "入力に戻る",
        onClick: () => patch({ step: "input" }),
        primary: true,
      },
    ];
  if (step === "disabled" || step === "norepo")
    actions = [{ label: "閉じる", onClick: p.onClose, primary: true }];

  const fail = failureView(s.failPhase, s.failKind, s.failError);
  const doneUrl = safeIssueUrl(s.issueUrl);

  return (
    <div className="inv-backdrop">
      <div
        className="inv-dialog"
        ref={dialogRef}
        tabIndex={-1}
        onKeyDown={trapTab}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="inv-head">
          <h2 id={titleId}>{heading}</h2>
          <button
            type="button"
            className="inv-close"
            onClick={p.onClose}
            disabled={step === "creating"}
            aria-label={step === "planning" ? "キャンセルして閉じる" : "閉じる"}
            title={step === "planning" ? "キャンセルして閉じる" : "閉じる"}
          >
            <svg
              aria-hidden="true"
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
            >
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </div>
        <div className="inv-body">
          {!hideArticle && (
            <div className="inv-article">
              <span className="inv-article-label">対象の記事</span>
              <span className="inv-article-title">{s.target.title}</span>
              <span className="inv-article-feed">{s.target.feedName}</span>
            </div>
          )}

          {step === "input" && (
            <>
              <div className="inv-field">
                <label htmlFor="inv-prompt">調査してほしいこと</label>
                <textarea
                  id="inv-prompt"
                  rows={5}
                  value={s.prompt}
                  aria-invalid={!!s.err}
                  placeholder="例: この変更で、既存の Lambda 関数（Python 3.12）に移行作業が必要かと、その手順を調べてほしい"
                  className={`inv-textarea${s.err ? " is-err" : ""}`}
                  onChange={(e) => patch({ prompt: e.target.value, err: "" })}
                />
                <div className="inv-field-foot">
                  <div className="inv-field-err">
                    {s.err && (
                      <div role="alert" className="inv-err-line">
                        <AlertIcon size={15} />
                        <span>{s.err}</span>
                      </div>
                    )}
                  </div>
                  <span
                    className={`inv-count${len > INSTRUCTION_MAX ? " is-over" : ""}`}
                  >
                    {len.toLocaleString("ja-JP")} /{" "}
                    {INSTRUCTION_MAX.toLocaleString("ja-JP")}
                  </span>
                </div>
              </div>
              <RepoLine repo={repo} />
              <p className="inv-note">
                「計画作成」を押すと、AI が調査を依頼する issue
                の案を作ります。issue
                は内容を確認して承認するまで作成されません。
              </p>
            </>
          )}

          {step === "planning" && (
            <>
              <div role="status" className="inv-planning">
                <div className="inv-planning-head">
                  <Spinner />
                  <span className="inv-planning-title">
                    {s.reviseActive
                      ? "issue の案を作り直しています…"
                      : "issue の案を作成しています…"}
                  </span>
                  <span className="inv-elapsed" aria-hidden="true">
                    経過 {formatElapsed(s.elapsed)}
                  </span>
                </div>
                <p>
                  {s.reviseActive
                    ? "現在の案と修正の指示をもとに、issue の案を作り直しています。"
                    : `「${s.prompt.trim().slice(0, 40)}${s.prompt.trim().length > 40 ? "…" : ""}」をもとに、調査の背景・進め方・完了の条件をまとめています。`}
                </p>
                {s.reviseActive && (
                  <div className="inv-revise-active">
                    <span>修正の指示</span>
                    <span className="inv-revise-text">{s.reviseActive}</span>
                  </div>
                )}
              </div>
              <div className="inv-info">
                <svg
                  aria-hidden="true"
                  width="15"
                  height="15"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                >
                  <circle cx="12" cy="12" r="9" />
                  <path d="M12 11v5.5M12 7.5v.01" />
                </svg>
                <span>
                  この処理はバックグラウンドでは続きません。ダイアログを閉じたり画面を移動したりすると、計画の作成はキャンセルされます。
                </span>
              </div>
            </>
          )}

          {reviewing && (
            <>
              <RepoLine repo={repo} />
              <div className="inv-field">
                <label htmlFor="inv-title">issue のタイトル</label>
                <input
                  id="inv-title"
                  className={`inv-input${s.titleErr ? " is-err" : ""}`}
                  value={s.title}
                  disabled={step === "creating"}
                  aria-invalid={!!s.titleErr}
                  onChange={(e) =>
                    patch({ title: e.target.value, titleErr: "" })
                  }
                />
                {s.titleErr && (
                  <div role="alert" className="inv-err-text">
                    {s.titleErr}
                  </div>
                )}
              </div>
              <div className="inv-field">
                <div className="inv-body-head">
                  <span id="inv-body-l">本文（Markdown）</span>
                  <div
                    role="tablist"
                    aria-labelledby="inv-body-l"
                    className="inv-tabs"
                  >
                    {(
                      [
                        ["edit", "編集"],
                        ["preview", "プレビュー"],
                      ] as const
                    ).map(([v, label]) => (
                      <button
                        key={v}
                        type="button"
                        role="tab"
                        aria-selected={s.tab === v}
                        className={s.tab === v ? "is-on" : ""}
                        onClick={() => patch({ tab: v })}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
                {s.tab === "edit" ? (
                  <textarea
                    aria-labelledby="inv-body-l"
                    rows={14}
                    value={s.body}
                    disabled={step === "creating"}
                    aria-invalid={!!s.bodyErr}
                    spellCheck={false}
                    className={`inv-textarea inv-md${s.bodyErr ? " is-err" : ""}`}
                    onChange={(e) =>
                      patch({ body: e.target.value, bodyErr: "" })
                    }
                  />
                ) : (
                  <div className="inv-preview">
                    {mdBlocks(s.body).map((b, i) =>
                      b.kind === "h" ? (
                        <h3 key={i}>{b.text}</h3>
                      ) : b.kind === "hr" ? (
                        <hr key={i} />
                      ) : b.kind === "li" ? (
                        <div key={i} className="inv-li">
                          <span aria-hidden="true">{b.mark}</span>
                          <span>{b.text}</span>
                        </div>
                      ) : (
                        <p key={i}>{b.text}</p>
                      ),
                    )}
                  </div>
                )}
                {s.bodyErr && (
                  <div role="alert" className="inv-err-text">
                    {s.bodyErr}
                  </div>
                )}
              </div>
              <div className="inv-revise">
                <div className="inv-revise-head">
                  <span>AI に案を作り直してもらう</span>
                  <span>
                    上のタイトルと本文は、そのまま直接編集できます。AI
                    に案ごと作り直してほしいときは、どう直したいかを書いてください（この欄の内容は
                    issue には入りません）。
                  </span>
                </div>
                <label htmlFor="inv-revise">修正の指示</label>
                <textarea
                  id="inv-revise"
                  rows={3}
                  value={s.revise}
                  disabled={step === "creating"}
                  className="inv-textarea inv-revise-input"
                  placeholder="例: 調査の範囲を東京リージョンに絞り、移行にかかる費用の試算も完了の条件に入れてほしい"
                  onChange={(e) =>
                    patch({ revise: e.target.value, reviseErr: "" })
                  }
                />
                {s.reviseErr && (
                  <div role="alert" className="inv-err-text">
                    {s.reviseErr}
                  </div>
                )}
                <div className="inv-revise-foot">
                  {!s.revise.trim() && (
                    <span>修正の指示を入力すると押せるようになります</span>
                  )}
                  <button
                    type="button"
                    className="inv-btn"
                    disabled={!s.revise.trim() || step === "creating"}
                    onClick={p.onRevise}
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
                      <path d="M20 11a8 8 0 1 0-2.3 5.7" />
                      <path d="M20 4v7h-7" />
                    </svg>
                    計画を作り直す
                  </button>
                </div>
              </div>
              {step === "creating" && (
                <div role="status" className="inv-creating">
                  <Spinner />
                  GitHub に issue を作成しています…
                </div>
              )}
            </>
          )}

          {step === "done" && (
            <div role="status" className="inv-done">
              <div className="inv-done-head">
                <span aria-hidden="true" className="inv-done-check">
                  <svg
                    width="13"
                    height="13"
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
                issue を作成しました
              </div>
              <p>
                調査は {repo ?? "投稿先のリポジトリ"} で行われます。 結果は
                issue のコメントで確認できます。
              </p>
              {doneUrl && (
                <a
                  className="inv-done-link"
                  href={doneUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <span className="inv-done-no">#{s.issueNo}</span>
                  <span className="inv-done-title">{s.title}</span>
                  <ExternalIcon />
                </a>
              )}
            </div>
          )}

          {step === "failed" && (
            <>
              <div role="alert" className="inv-fail">
                <div className="inv-fail-title">
                  <AlertIcon />
                  {fail.title}
                </div>
                <p>{fail.text}</p>
                <div className="inv-fail-code">{fail.code}</div>
              </div>
              <p className="inv-note">{fail.keep}</p>
            </>
          )}

          {step === "cancelled" && (
            <div role="status" className="inv-cancelled">
              <div>計画の作成をキャンセルしました</div>
              <p>
                issue
                の案は作成されていません。入力した調査内容は残っているので、見直してからもう一度計画を作成できます。
              </p>
            </div>
          )}

          {(step === "disabled" || step === "norepo") && (
            <div className="inv-unavail">
              <div className="inv-unavail-title">
                {step === "disabled"
                  ? "調査機能は無効になっています"
                  : "投稿先のリポジトリが設定されていません"}
              </div>
              <p>
                {step === "disabled"
                  ? "設定ファイルで調査機能を有効にしてアプリを再起動すると、記事から調査を依頼する GitHub issue を作成できます。"
                  : "設定ファイルに、調査用の issue を作成するリポジトリを owner/repo の形式で指定し、アプリを再起動してください。"}
              </p>
              <code>
                {step === "disabled"
                  ? "investigation:\n  enabled: true\n  repository: owner/repo"
                  : "investigation:\n  repository: owner/repo"}
              </code>
            </div>
          )}
        </div>
        <div className="inv-foot">
          {actions.map((a) => (
            <button
              key={a.label}
              type="button"
              className={`inv-btn${a.primary ? " is-primary" : ""}${a.left ? " is-left" : ""}`}
              disabled={a.disabled}
              onClick={a.onClick}
            >
              {a.busy && <Spinner />}
              {a.label}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
