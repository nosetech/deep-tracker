import assert from "node:assert/strict";
import { test } from "node:test";

import type { Investigation } from "./api/types.ts";
import {
  INSTRUCTION_MAX,
  badgeView,
  canOpen,
  checkInstruction,
  checkIssue,
  checkRevise,
  composeRevision,
  failureView,
  formatElapsed,
  historyCountLabel,
  mdBlocks,
  safeIssueUrl,
  statusView,
  stepForOpen,
} from "./investigation.ts";

const inv = (patch: Partial<Investigation> = {}): Investigation => ({
  id: 1,
  article_id: 1,
  instruction: "調べて",
  status: "drafted",
  draft_title: "t",
  draft_body: "b",
  issue_number: null,
  issue_url: null,
  error: null,
  rate_limited: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...patch,
});

test("調査内容は空・上限超過をエラーにする", () => {
  assert.match(checkInstruction("  \n"), /入力してください/);
  assert.match(checkInstruction("あ".repeat(INSTRUCTION_MAX + 1)), /文字以内/);
  assert.equal(checkInstruction(" 調べて "), "");
  assert.match(checkRevise(""), /入力してください/);
  assert.equal(checkRevise("範囲を絞る"), "");
});

test("承認時はタイトル・本文の空と上限を検証する", () => {
  assert.deepEqual(checkIssue("a", "b"), { title: "", body: "" });
  const e = checkIssue(" ", "\n");
  assert.ok(e.title && e.body);
  assert.ok(checkIssue("a".repeat(257), "b").title);
});

test("作り直しは元の調査内容に修正の指示を添える", () => {
  const s = composeRevision(" 元 ", " 絞る ");
  assert.ok(s.startsWith("元\n"));
  assert.ok(s.endsWith("絞る"));
});

test("経過時間は m:ss", () => {
  assert.equal(formatElapsed(0), "0:00");
  assert.equal(formatElapsed(75), "1:15");
});

test("mdBlocks は見出し・箇条書き・番号・水平線・段落に分ける", () => {
  const b = mdBlocks("## 背景\n\n- a\n1. b\n---\n本文");
  assert.deepEqual(
    b.map((x) => [x.kind, x.text, x.mark]),
    [
      ["h", "背景", ""],
      ["li", "a", "•"],
      ["li", "b", "1."],
      ["hr", "", ""],
      ["p", "本文", ""],
    ],
  );
});

test("利用制限は再試行の促しと解除予定を出す", () => {
  const v = failureView(
    "plan",
    "limit",
    "利用制限に達しました（解除予定: 13:00）",
  );
  assert.equal(v.code, "rate_limited");
  assert.match(v.text, /解除予定: 13:00/);
});

test("失敗は段階ごとに案の扱いを案内する", () => {
  assert.equal(failureView("plan", "error", null).code, "plan_failed");
  const c = failureView("create", "error", "403");
  assert.equal(c.code, "github_error");
  assert.equal(c.text, "403");
  assert.match(c.keep, /案は残っています/);
});

test("状態チップ・履歴の件数・開けるか", () => {
  assert.equal(statusView("created").tone, "ok");
  assert.equal(statusView("failed").tone, "err");
  assert.equal(statusView("cancelled").label, "キャンセル");
  assert.equal(
    historyCountLabel([inv({ status: "created" }), inv({ status: "failed" })]),
    "2件（issue 1件）",
  );
  assert.equal(historyCountLabel([]), "");
  assert.ok(canOpen(inv()));
  assert.ok(!canOpen(inv({ status: "created" })));
});

test("バッジは1件は番号、複数は件数。無ければ null", () => {
  assert.equal(badgeView([]), null);
  assert.equal(badgeView([{ number: 9, url: "u" }])?.label, "調査 #9");
  const b = badgeView(
    [
      { number: 9, url: "u" },
      { number: 10, url: "v" },
    ],
    "o/r",
  );
  assert.equal(b?.label, "調査 2件");
  assert.equal(b?.tip, "調査の issue: #9、#10（o/r）");
});

test("issue のURLは http(s) のみリンクにする", () => {
  assert.equal(
    safeIssueUrl("https://github.com/o/r/issues/1"),
    "https://github.com/o/r/issues/1",
  );
  assert.equal(safeIssueUrl("javascript:alert(1)"), null);
  assert.equal(safeIssueUrl(null), null);
});

test("既存の行を開く段階: 案があれば確認、無ければ失敗（計画）", () => {
  assert.deepEqual(stepForOpen(inv()), { step: "review", failPhase: "create" });
  assert.deepEqual(stepForOpen(inv({ status: "failed" })), {
    step: "failed",
    failPhase: "create",
  });
  assert.deepEqual(
    stepForOpen(inv({ status: "failed", draft_title: null, draft_body: null })),
    { step: "failed", failPhase: "plan" },
  );
});
