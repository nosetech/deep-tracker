import type { Investigation, InvestigationIssue } from "./api/types";

// 調査指示（#183）の画面ロジック。画面（InvestigationDialog）の状態遷移・表示文言を純粋関数に分離する。

/** 調査内容の最大文字数（デザインの値。バックエンドの上限 4000 に収まる） */
export const INSTRUCTION_MAX = 2000;
/** 「計画を作り直す」の修正の指示の最大文字数 */
export const REVISE_MAX = 1000;

/** ダイアログの段階。disabled / norepo は調査機能の設定が不足しているとき */
export type Step =
  | "input"
  | "planning"
  | "review"
  | "creating"
  | "done"
  | "failed"
  | "cancelled"
  | "disabled"
  | "norepo";

export type FailPhase = "plan" | "create";
export type FailKind = "error" | "limit";

export function checkInstruction(text: string): string {
  const t = text.trim();
  if (!t) return "調査内容を入力してください。";
  if (t.length > INSTRUCTION_MAX)
    return `${INSTRUCTION_MAX.toLocaleString("ja-JP")}文字以内で入力してください（現在 ${t.length.toLocaleString("ja-JP")}文字）。`;
  return "";
}

export function checkRevise(text: string): string {
  const t = text.trim();
  if (!t) return "修正の指示を入力してください。";
  if (t.length > REVISE_MAX)
    return `修正の指示は${REVISE_MAX.toLocaleString("ja-JP")}文字以内で入力してください（現在 ${t.length.toLocaleString("ja-JP")}文字）。`;
  return "";
}

/** 承認時の入力検証（バックエンドの 422 を手前で防ぐ） */
export function checkIssue(
  title: string,
  body: string,
): { title: string; body: string } {
  const t = title.trim();
  return {
    title: !t
      ? "タイトルを入力してください。"
      : t.length > 256
        ? "タイトルは256文字以内にしてください。"
        : "",
    body: !body.trim()
      ? "本文を入力してください。"
      : body.trim().length > 60000
        ? "本文は60000文字以内にしてください。"
        : "",
  };
}

/**
 * 計画の作り直し用の調査内容。バックエンドには修正用のAPIが無いため、
 * 元の調査内容に修正の指示を添えた新しい調査指示として作る。
 */
export function composeRevision(prompt: string, revise: string): string {
  return `${prompt.trim()}\n\n## 前回の案への修正の指示\n${revise.trim()}`;
}

/** 経過時間を m:ss にする */
export function formatElapsed(sec: number): string {
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}

export type MdBlock = {
  kind: "h" | "p" | "li" | "hr";
  text: string;
  mark: string;
};

/** プレビュー用の簡易Markdown分割（見出し・箇条書き・水平線・段落のみ） */
export function mdBlocks(text: string): MdBlock[] {
  return text
    .split("\n")
    .filter((l) => l.trim() !== "")
    .map((l): MdBlock => {
      if (/^-{3,}\s*$/.test(l)) return { kind: "hr", text: "", mark: "" };
      let m = l.match(/^#{1,6}\s+(.*)$/);
      if (m) return { kind: "h", text: m[1], mark: "" };
      m = l.match(/^\s*[-*]\s+(.*)$/);
      if (m) return { kind: "li", text: m[1], mark: "•" };
      m = l.match(/^\s*(\d+)\.\s+(.*)$/);
      if (m) return { kind: "li", text: m[2], mark: `${m[1]}.` };
      return { kind: "p", text: l, mark: "" };
    });
}

export type FailureView = {
  title: string;
  text: string;
  code: string;
  keep: string;
};

const MAX_ERROR_CHARS = 300;

/** 失敗の表示。利用制限（rate_limited）は翻訳・サマリと同じ再試行の促し方にする */
export function failureView(
  phase: FailPhase,
  kind: FailKind,
  error: string | null,
): FailureView {
  const detail = (error ?? "").trim().slice(0, MAX_ERROR_CHARS);
  if (kind === "limit") {
    const m = /（解除予定: ([^）]+)）/.exec(error ?? "");
    return {
      title: "AIの利用制限に達しました",
      text: `時間をおいて再試行してください。${m ? `解除予定: ${m[1]}` : ""}`,
      code: "rate_limited",
      keep: "入力した調査内容は残っています。制限の解除後に「再試行」を押してください。",
    };
  }
  if (phase === "create") {
    return {
      title: "issue を作成できませんでした",
      text:
        detail ||
        "GitHub への issue の作成に失敗しました。設定と gh のログイン状態を確認してください。",
      code: "github_error",
      keep: "issue の案は残っています。修正してから再試行できます。",
    };
  }
  return {
    title: "issue の案を作成できませんでした",
    text: detail || "AI から案を受け取れませんでした。もう一度お試しください。",
    code: "plan_failed",
    keep: "入力した調査内容は残っています。",
  };
}

export type StatusView = {
  label: string;
  tone: "accent" | "ok" | "err" | "muted";
};

/** 履歴の状態チップ */
export function statusView(status: Investigation["status"]): StatusView {
  switch (status) {
    case "drafting":
      return { label: "計画作成中", tone: "accent" };
    case "drafted":
      return { label: "案の確認中", tone: "accent" };
    case "creating":
      return { label: "issue作成中", tone: "accent" };
    case "created":
      return { label: "issue作成済み", tone: "ok" };
    case "failed":
      return { label: "失敗", tone: "err" };
    default:
      return { label: "キャンセル", tone: "muted" };
  }
}

/** 履歴から開けるか（案の確認中、または失敗） */
export function canOpen(inv: Investigation): boolean {
  return inv.status === "drafted" || inv.status === "failed";
}

/** 履歴の件数表示。「3件（issue 2件）」 */
export function historyCountLabel(rows: Investigation[]): string {
  if (!rows.length) return "";
  const made = rows.filter((r) => r.status === "created").length;
  return `${rows.length}件${made ? `（issue ${made}件）` : ""}`;
}

export type BadgeView = { label: string; tip: string };

/** 記事一覧のカードに付けるバッジ。作成済みissueが無ければ null */
export function badgeView(
  issues: InvestigationIssue[],
  repository?: string | null,
): BadgeView | null {
  if (!issues.length) return null;
  const nums = issues.map((i) => `#${i.number}`).join("、");
  return {
    label:
      issues.length === 1
        ? `調査 #${issues[0].number}`
        : `調査 ${issues.length}件`,
    tip: `調査の issue: ${nums}${repository ? `（${repository}）` : ""}`,
  };
}

/** 外部リンクにしてよいURLか（http / https のみ） */
export function safeIssueUrl(url: string | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? url : null;
  } catch {
    return null;
  }
}

/** 既存の行から開くときの段階。案があれば確認、無ければ入力へ */
export function stepForOpen(inv: Investigation): {
  step: Step;
  failPhase: FailPhase;
} {
  if (inv.draft_title !== null && inv.draft_body !== null) {
    return {
      step: inv.status === "failed" ? "failed" : "review",
      failPhase: "create",
    };
  }
  return { step: "failed", failPhase: "plan" };
}
