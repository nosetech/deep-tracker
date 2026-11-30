"use client";

import { useState } from "react";
import { useToast } from "@/components/Toast";
import { api } from "@/lib/api/client";
import { formatShort } from "@/lib/format";
import type { ArticleFeedback, FeedbackValue } from "@/lib/api/types";

const LABEL: Record<FeedbackValue, string> = {
  interested: "興味あり",
  not_interested: "興味なし",
};

function LikeIcon({ filled }: { filled: boolean }) {
  return (
    <svg
      aria-hidden="true"
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinejoin="round"
    >
      <path d="M7.5 10.5v9h-3.5v-9h3.5zM7.5 10.5l3.6-6.6a1.9 1.9 0 0 1 3.5 1.3l-.7 4.3h5a2 2 0 0 1 2 2.4l-1.3 6.2a2 2 0 0 1-2 1.4H7.5" />
    </svg>
  );
}

function DislikeIcon({ filled }: { filled: boolean }) {
  return (
    <svg
      aria-hidden="true"
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinejoin="round"
    >
      <path d="M16.5 13.5v-9h3.5v9h-3.5zM16.5 13.5l-3.6 6.6a1.9 1.9 0 0 1-3.5-1.3l.7-4.3h-5a2 2 0 0 1-2-2.4l1.3-6.2a2 2 0 0 1 2-1.4h9.1" />
    </svg>
  );
}

/**
 * 記事詳細の「興味あり／興味なし」。
 * 選択中を再押下で取り消し、反対側の押下で切り替える。通信中は押したボタンにスピナーを出し、
 * 両ボタンを無効にする。失敗時は表示を変えずにエラートーストを出す。
 * 記事が切り替わったら key で作り直す前提（通信中の状態を持ち越さない）。
 */
export function ArticleFeedbackCard({
  articleId,
  feedback,
  onChange,
}: {
  articleId: number;
  feedback: ArticleFeedback | null;
  onChange: (feedback: ArticleFeedback | null) => void;
}) {
  const toast = useToast();
  const [pending, setPending] = useState<FeedbackValue | null>(null);
  const current = feedback?.value ?? null;

  const press = async (v: FeedbackValue) => {
    if (pending) return;
    const target = current === v ? null : v;
    setPending(v);
    try {
      const res = await api.setArticleFeedback(articleId, target);
      onChange(res.feedback);
    } catch {
      toast(
        target
          ? "フィードバックを保存できませんでした。時間をおいて再試行してください。"
          : "フィードバックを取り消せませんでした。時間をおいて再試行してください。",
        "error",
      );
    } finally {
      setPending(null);
    }
  };

  const note = feedback
    ? `${formatShort(feedback.updated_at)} に「${LABEL[feedback.value]}」を記録しました。もう一度押すと取り消せます。`
    : "AIのおすすめや要約に反映されます。既読・未読の状態は変わりません。";

  return (
    <div className="det-fb">
      <div className="det-fb-text">
        <span id="det-fb-label" className="det-fb-label">
          この記事に興味はありますか？
        </span>
        <span className="det-fb-note">{note}</span>
      </div>
      <div className="det-fb-group" role="group" aria-labelledby="det-fb-label">
        {(["interested", "not_interested"] as const).map((v) => {
          const on = current === v;
          const busy = pending === v;
          const Icon = v === "interested" ? LikeIcon : DislikeIcon;
          return (
            <button
              key={v}
              type="button"
              className={`det-fb-btn is-${v === "interested" ? "like" : "dislike"}${on ? " is-on" : ""}${pending && !busy ? " is-dim" : ""}`}
              aria-pressed={on}
              aria-busy={busy}
              disabled={pending !== null}
              onClick={() => void press(v)}
            >
              {busy ? (
                <span className="skel-spin" aria-hidden="true" />
              ) : (
                <Icon filled={on} />
              )}
              {LABEL[v]}
            </button>
          );
        })}
      </div>
    </div>
  );
}
