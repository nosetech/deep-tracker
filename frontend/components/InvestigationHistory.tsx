"use client";

import { useCallback, useEffect, useState, type RefObject } from "react";
import { ApiError, api } from "@/lib/api/client";
import type { Investigation, InvestigationIssue } from "@/lib/api/types";
import { formatShort } from "@/lib/format";
import {
  badgeView,
  canOpen,
  historyCountLabel,
  safeIssueUrl,
  statusView,
} from "@/lib/investigation";
import {
  InvestigateIcon,
  useInvestigationDialog,
  type InvestigationTarget,
} from "@/components/InvestigationDialog";

/** 記事一覧のカードの「調査 #9」「調査 2件」バッジ。作成済みissueが無ければ何も出さない */
export function InvestigationBadge({
  issues,
}: {
  issues: InvestigationIssue[];
}) {
  const b = badgeView(issues);
  if (!b) return null;
  return (
    <span className="inv-badge" title={b.tip}>
      <InvestigateIcon size={10} />
      {b.label}
    </span>
  );
}

/** カードの「調査指示」ボタン（PC は文字付き、モバイルはアイコンのみ） */
export function InvestigateButtons({ onClick }: { onClick: () => void }) {
  return (
    <>
      <button type="button" className="art-inv" onClick={onClick}>
        <InvestigateIcon />
        調査指示
      </button>
      <button
        type="button"
        className="art-inv-m"
        aria-label="調査指示"
        onClick={onClick}
      >
        <InvestigateIcon size={19} />
      </button>
    </>
  );
}

function errorCode(e: unknown): string {
  if (e instanceof ApiError) return `fetch_failed · ${e.status}`;
  return "fetch_failed";
}

/** 記事詳細の「調査指示」セクション（履歴と新規ボタン）。ダイアログも持つ */
export function InvestigationSection({
  target,
  openRef,
  onChanged,
}: {
  target: InvestigationTarget;
  /** 親の「調査指示」ボタンからダイアログを開くためのハンドル */
  openRef?: RefObject<(() => void) | null>;
  onChanged?: () => void;
}) {
  const [rows, setRows] = useState<Investigation[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tick, setTick] = useState(0);
  const articleId = target.id;

  useEffect(() => {
    let cancelled = false;
    api
      .listInvestigations(articleId)
      .then((r) => {
        if (cancelled) return;
        setRows(r);
        setError(null);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setError(e);
      });
    return () => {
      cancelled = true;
    };
  }, [articleId, tick]);

  const reload = useCallback(() => {
    setTick((n) => n + 1);
    onChanged?.();
  }, [onChanged]);

  const inv = useInvestigationDialog(reload);
  const { open } = inv;
  useEffect(() => {
    if (!openRef) return;
    openRef.current = () => open(target);
    return () => {
      openRef.current = null;
    };
  }, [openRef, open, target]);
  const loading = rows === null && error === null;
  const count = rows ? historyCountLabel(rows) : "";

  return (
    <section className="inv-hist" aria-labelledby="inv-hist-h">
      <div className="inv-hist-head">
        <h2 id="inv-hist-h">調査指示</h2>
        <span className="inv-hist-count">{count}</span>
        <button
          type="button"
          className="inv-hist-new"
          onClick={() => inv.open(target)}
        >
          <svg
            aria-hidden="true"
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
          >
            <path d="M12 5v14M5 12h14" />
          </svg>
          新しい調査指示
        </button>
      </div>
      {loading && (
        <div className="inv-hist-loading" aria-busy="true">
          <div>
            <span className="skel-spin" aria-hidden="true" />
            <span>調査指示の履歴を読み込み中…</span>
          </div>
          <div className="inv-skel" style={{ width: "82%" }} />
          <div className="inv-skel" style={{ width: "40%", height: 12 }} />
          <div className="inv-skel" style={{ width: "64%" }} />
        </div>
      )}
      {rows === null && error !== null && (
        <div role="alert" className="inv-hist-err">
          <div className="inv-hist-err-title">
            <svg
              aria-hidden="true"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
            >
              <circle cx="12" cy="12" r="9" />
              <path d="M12 7.5v5.5M12 16.5v.01" />
            </svg>
            調査指示の履歴を読み込めませんでした
          </div>
          <p>APIサーバーとの通信状況を確認して、もう一度お試しください。</p>
          <div className="inv-fail-code">{errorCode(error)}</div>
          <div>
            <button
              type="button"
              onClick={() => {
                setError(null);
                setTick((n) => n + 1);
              }}
            >
              再試行
            </button>
          </div>
        </div>
      )}
      {rows !== null && rows.length === 0 && (
        <div className="inv-hist-empty">
          この記事への調査指示はまだありません。「新しい調査指示」から調査内容を書くと、AIが調査依頼の
          GitHub issue の案を作ります。
        </div>
      )}
      {rows !== null && rows.length > 0 && (
        <div className="inv-hist-list">
          {rows.map((v) => {
            const st = statusView(v.status);
            const url =
              v.status === "created" ? safeIssueUrl(v.issue_url) : null;
            return (
              <div key={v.id} className="inv-hist-row">
                <span className="inv-hist-text" title={v.instruction}>
                  {v.instruction}
                </span>
                <span className="inv-hist-meta">
                  <span className={`inv-chip is-${st.tone}`}>
                    <i aria-hidden="true" />
                    {st.label}
                  </span>
                  {url && (
                    <a
                      className="inv-hist-link"
                      href={url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      #{v.issue_number}
                      <svg
                        aria-hidden="true"
                        width="11"
                        height="11"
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
                  <span style={{ fontVariantNumeric: "tabular-nums" }}>
                    {formatShort(v.created_at)}
                  </span>
                  {canOpen(v) && (
                    <button
                      type="button"
                      className="inv-hist-open"
                      onClick={() => inv.open(target, v)}
                    >
                      {v.status === "drafted" ? "案を開く" : "開く"}
                    </button>
                  )}
                </span>
              </div>
            );
          })}
        </div>
      )}
      {inv.dialog}
    </section>
  );
}
