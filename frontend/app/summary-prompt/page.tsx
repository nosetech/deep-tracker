"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useToast } from "@/components/Toast";
import { ApiErrorPanel } from "@/components/states";
import { ApiError, api } from "@/lib/api/client";
import type { SummaryPrompt, SummaryPromptVersion } from "@/lib/api/types";
import { formatShort } from "@/lib/format";
import {
  diffStat,
  lineDiff,
  promptError,
  promptLength,
} from "@/lib/summary-prompt";

const SAVE_FAILED =
  "プロンプトを保存できませんでした。時間をおいて再試行してください。";

// 入力欄の下に出す検証エラー（それ以外の失敗はトーストだけで知らせる）
const INPUT_ERROR_CODES = new Set([
  "prompt_empty",
  "prompt_too_long",
  "prompt_unchanged",
]);

const num = (n: number) => n.toLocaleString("en-US");

function toastReason(code: string): string {
  if (code === "prompt_empty") return "プロンプトが空です";
  if (code === "prompt_too_long") return "文字数の上限を超えています";
  return "現在のバージョンと同じ内容です";
}

export default function SummaryPromptPage() {
  const toast = useToast();
  const [prompt, setPrompt] = useState<SummaryPrompt | null>(null);
  const [versions, setVersions] = useState<SummaryPromptVersion[] | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [retrying, setRetrying] = useState(false);
  const [draft, setDraft] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  // 差分を見ている版のID。null は最新の版
  const [selected, setSelected] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const [p, v] = await Promise.all([
        api.getSummaryPrompt(),
        api.listSummaryPromptVersions(),
      ]);
      setPrompt(p);
      setVersions(v);
      setDraft(p.body);
      setLoadError(null);
    } catch (e) {
      setLoadError(e);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const retry = async () => {
    setRetrying(true);
    await load();
    setRetrying(false);
  };

  const save = async () => {
    if (busy || !prompt) return;
    const clientErr = promptError(draft, prompt.body, prompt.max_length);
    if (clientErr) {
      setErr(clientErr);
      toast(
        `プロンプトを保存できませんでした（${toastReason(
          !draft.trim()
            ? "prompt_empty"
            : promptLength(draft) > prompt.max_length
              ? "prompt_too_long"
              : "prompt_unchanged",
        )}）`,
        "error",
      );
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const saved = await api.saveSummaryPrompt(draft);
      const v = await api.listSummaryPromptVersions();
      setPrompt(saved);
      setVersions(v);
      setDraft(saved.body);
      setSelected(null);
      toast(`バージョン ${saved.version_id} として保存しました`, "success");
    } catch (e) {
      if (e instanceof ApiError && INPUT_ERROR_CODES.has(e.code ?? "")) {
        setErr(e.message);
        toast(
          `プロンプトを保存できませんでした（${toastReason(e.code ?? "")}）`,
          "error",
        );
      } else {
        toast(SAVE_FAILED, "error");
      }
    } finally {
      setBusy(false);
    }
  };

  const resetToDefault = () => {
    if (!prompt) return;
    setDraft(prompt.default_body);
    setErr("");
    toast(
      "デフォルトのプロンプトを読み込みました。保存すると新しいバージョンとして記録されます。",
    );
  };

  const rows = useMemo(() => {
    if (!prompt || !versions) return [];
    // versions は新しい順。1つ古い版（最古の版はデフォルト）との差分を数える
    return versions.map((v, i) => {
      const prev = versions[i + 1] ?? null;
      const lines = lineDiff(prev ? prev.body : prompt.default_body, v.body);
      return { version: v, prev, lines, stat: diffStat(lines) };
    });
  }, [prompt, versions]);

  const loading = !loadError && (!prompt || !versions);
  const dirty = !!prompt && draft !== prompt.body;
  const len = promptLength(draft);
  const over = !!prompt && len > prompt.max_length;
  const sel = rows.find((r) => r.version.id === selected) ?? rows[0] ?? null;

  return (
    <div className="sp-page">
      <Link href="/" className="sp-back">
        <svg
          aria-hidden="true"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M15 18l-6-6 6-6" />
        </svg>
        サマリへ戻る
      </Link>
      <h1 className="page-title sp-title">サマリのプロンプト</h1>
      <p className="sp-lead">
        サマリを生成するときに AI
        へ渡す基本プロンプトを編集します。保存するたびに新しいバージョンとして履歴に残り、変更内容を差分で確認できます。
      </p>

      {loadError !== null && (
        <ApiErrorPanel
          onRetry={() => void retry()}
          retrying={retrying}
          error={loadError}
        />
      )}
      {loading && (
        <div className="sp-loading" aria-busy="true">
          <span className="skel-spin" aria-hidden="true" />
          プロンプトを読み込み中…
        </div>
      )}

      {prompt && versions && (
        <div className="sp-cols">
          <div className="sp-left">
            <div className="sp-current">
              <span className="sp-current-label">現在のプロンプト</span>
              <span
                className={`sp-chip${prompt.is_default ? "" : " sp-chip-ver"}`}
              >
                {prompt.is_default
                  ? "デフォルト"
                  : `バージョン ${prompt.version_id}`}
              </span>
              <span className="sp-meta">
                {prompt.updated_at
                  ? `保存 ${formatShort(prompt.updated_at)}`
                  : "未編集"}
              </span>
              {dirty && (
                <span role="status" className="sp-dirty">
                  <span aria-hidden="true" className="sp-dirty-dot" />
                  未保存の変更があります
                </span>
              )}
            </div>

            <div className="sp-editor">
              <label htmlFor="dt-prompt" className="sp-label">
                基本プロンプト
              </label>
              <textarea
                id="dt-prompt"
                className={`sp-textarea${err ? " is-err" : ""}`}
                value={draft}
                spellCheck={false}
                aria-invalid={!!err}
                aria-describedby="dt-prompt-count"
                onChange={(e) => {
                  setDraft(e.target.value);
                  setErr("");
                }}
              />
              <div className="sp-foot">
                <div className="sp-foot-err">
                  {err && (
                    <div role="alert" className="int-err">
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
                        <path d="M12 7.5v5.5M12 16.5v.01" />
                      </svg>
                      <span>{err}</span>
                    </div>
                  )}
                </div>
                <span
                  id="dt-prompt-count"
                  className={`sp-count${over ? " is-over" : ""}`}
                >
                  {num(len)} / {num(prompt.max_length)}
                </span>
              </div>
              <div className="sp-actions">
                <button
                  type="button"
                  className="sp-btn"
                  disabled={busy || draft === prompt.default_body}
                  onClick={resetToDefault}
                >
                  デフォルトに戻す
                </button>
                <button
                  type="button"
                  className="sp-btn sp-btn-primary"
                  disabled={busy}
                  onClick={() => void save()}
                >
                  {busy && <span className="skel-spin" aria-hidden="true" />}
                  {busy ? "保存中…" : "保存"}
                </button>
              </div>
            </div>

            <div className="sp-note">
              <div className="sp-note-row">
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
                  出力形式（JSON: overview / topics /
                  article_ids）とサマリ用グループ別の指示はシステム側で自動的に付与されます。ここで編集するのは基本プロンプト部分のみです。
                </span>
              </div>
              <details className="sp-details">
                <summary>末尾に付与される出力形式の指示を表示</summary>
                <pre aria-label="システムが付与する出力形式の指示（読み取り専用）">
                  {prompt.output_format}
                </pre>
              </details>
            </div>
          </div>

          <aside className="sp-aside" aria-label="プロンプトの履歴">
            <div className="sp-hist-head">
              <h2>履歴</h2>
              {rows.length > 0 && (
                <span className="sp-meta">{rows.length}件 · 新しい順</span>
              )}
            </div>
            {rows.length === 0 ? (
              <div className="sp-empty">
                まだ保存されたバージョンはありません。
                <br />
                現在はデフォルトのプロンプトでサマリを生成しています。編集して保存すると、ここに履歴が残ります。
              </div>
            ) : (
              <>
                <div role="listbox" aria-label="バージョン" className="sp-list">
                  {rows.map((r, i) => {
                    const on = sel?.version.id === r.version.id;
                    return (
                      <button
                        key={r.version.id}
                        type="button"
                        role="option"
                        aria-selected={on}
                        className={`sp-row${on ? " is-on" : ""}`}
                        onClick={() => setSelected(r.version.id)}
                      >
                        <span className="sp-row-main">
                          <span className="sp-row-name">
                            バージョン {r.version.id}
                            {i === 0 && <span className="sp-now">現在</span>}
                          </span>
                          <span className="sp-meta">
                            {formatShort(r.version.created_at)} ·{" "}
                            {num(promptLength(r.version.body))}文字
                          </span>
                        </span>
                        <span
                          className="sp-stat"
                          aria-label={`${r.stat.added}行追加、${r.stat.removed}行削除`}
                        >
                          <span className="sp-add">+{r.stat.added}</span>{" "}
                          <span className="sp-del">−{r.stat.removed}</span>
                        </span>
                      </button>
                    );
                  })}
                </div>

                {sel && (
                  <div className="sp-diff">
                    <div className="sp-diff-head">
                      <h3>バージョン {sel.version.id} の変更</h3>
                      <span className="sp-meta">
                        {sel.prev
                          ? `バージョン ${sel.prev.id} との差分`
                          : "デフォルトとの差分"}
                      </span>
                      <span className="sp-stat">
                        <span className="sp-add">+{sel.stat.added}</span>{" "}
                        <span className="sp-del">−{sel.stat.removed}</span>
                      </span>
                    </div>
                    {sel.stat.added + sel.stat.removed === 0 ? (
                      <div className="sp-diff-none">
                        {sel.prev
                          ? `バージョン ${sel.prev.id} と内容が同じため、差分はありません。`
                          : "デフォルトと内容が同じため、差分はありません。"}
                      </div>
                    ) : (
                      <div
                        role="table"
                        aria-label={`バージョン ${sel.version.id} の変更`}
                        className="sp-diff-body"
                      >
                        {sel.lines.map((l, i) => (
                          <div
                            key={i}
                            role="row"
                            className={`sp-line${
                              l.type === "+"
                                ? " is-add"
                                : l.type === "-"
                                  ? " is-del"
                                  : ""
                            }`}
                          >
                            <span role="cell" className="sp-no">
                              {l.oldNo}
                            </span>
                            <span role="cell" className="sp-no sp-no-new">
                              {l.newNo}
                            </span>
                            <span
                              role="cell"
                              className="sp-sign"
                              aria-label={
                                l.type === "+"
                                  ? "追加"
                                  : l.type === "-"
                                    ? "削除"
                                    : "変更なし"
                              }
                            >
                              {l.type === "+" ? "+" : l.type === "-" ? "−" : ""}
                            </span>
                            <span role="cell" className="sp-text">
                              {l.text || " "}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
