import assert from "node:assert/strict";
import { test } from "node:test";

import type { RecommendationStatus } from "./api/types.ts";
import {
  buildRecQuery,
  defaultRecFilter,
  isRecFilterActive,
  lastScoredLabel,
  minOptions,
  parseRecFilter,
  recState,
  rescoreErrorView,
  scoreAria,
  scoreTier,
} from "./recommend.ts";

const status = (
  patch: Partial<RecommendationStatus> = {},
): RecommendationStatus => ({
  last_scored_at: null,
  scored_count: 3,
  stale_count: 0,
  rescore_status: "none",
  has_interest: true,
  enabled: true,
  min_score: 60,
  window_days: 14,
  rescore_job_id: null,
  rescore_article_count: null,
  rescore_error: null,
  rescore_rate_limited: false,
  rescore_reset_text: null,
  ...patch,
});

test("段階のしきい値は 80 / 60", () => {
  assert.equal(scoreTier(100), "strong");
  assert.equal(scoreTier(80), "strong");
  assert.equal(scoreTier(79), "mid");
  assert.equal(scoreTier(60), "mid");
  assert.equal(scoreTier(59), "low");
  assert.equal(scoreTier(0), "low");
});

test("読み上げ名に段階名と古いスコアの印を含める", () => {
  assert.equal(scoreAria(92, false), "おすすめ度 92点・強く関連");
  assert.equal(scoreAria(65, true), "おすすめ度 65点・関連あり（古いスコア）");
});

test("スコア下限の選択肢に設定の下限を加える", () => {
  assert.deepEqual(minOptions(60), [60, 70, 80]);
  assert.deepEqual(minOptions(50), [50, 60, 70, 80]);
  assert.deepEqual(minOptions(0), [60, 70, 80]);
});

test("既定の条件は設定の下限。変えると絞り込み中になる", () => {
  const d = defaultRecFilter(60);
  assert.deepEqual(d, {
    feed: "all",
    period: "all",
    min: "60",
    hideRead: false,
  });
  assert.equal(defaultRecFilter(0).min, "all");
  assert.equal(isRecFilterActive(d, 60), false);
  assert.equal(isRecFilterActive({ ...d, min: "all" }, 60), true);
  assert.equal(isRecFilterActive({ ...d, hideRead: true }, 60), true);
  assert.equal(isRecFilterActive({ ...d, feed: "g:2" }, 60), true);
});

test("保存値の検証", () => {
  const ok = { feed: "g:3", period: "7", min: "70", hideRead: true };
  assert.deepEqual(parseRecFilter(ok), ok);
  assert.equal(parseRecFilter(null), null);
  assert.equal(parseRecFilter({ ...ok, period: "30" }), null);
  assert.equal(parseRecFilter({ ...ok, min: "abc" }), null);
  assert.equal(parseRecFilter({ ...ok, feed: "x" }), null);
  assert.equal(parseRecFilter({ ...ok, hideRead: "yes" }), null);
});

test("取得条件: 期間すべては対象期間、下限すべては0、既読を非表示は未読のみ", () => {
  const now = Date.UTC(2026, 9, 15);
  const q = buildRecQuery(defaultRecFilter(60), 14, now);
  assert.equal(q.since, new Date(now - 14 * 86400000).toISOString());
  assert.equal(q.min_score, 60);
  assert.equal(q.unread_only, undefined);
  const q2 = buildRecQuery(
    { feed: "5", period: "3", min: "all", hideRead: true },
    14,
    now,
  );
  assert.equal(q2.since, new Date(now - 3 * 86400000).toISOString());
  assert.equal(q2.min_score, 0);
  assert.equal(q2.feed_id, 5);
  assert.equal(q2.unread_only, true);
  assert.equal(
    buildRecQuery({ ...defaultRecFilter(60), feed: "g:2" }, 14, now).group_id,
    2,
  );
});

test("最終計算の表示", () => {
  assert.equal(lastScoredLabel(null), "未計算");
  const d = new Date(2026, 8, 30, 9, 5);
  assert.equal(lastScoredLabel(d.toISOString()), "最終計算 9/30 09:05");
});

test("画面の状態", () => {
  assert.equal(recState(status({ enabled: false })), "disabled");
  assert.equal(recState(status({ has_interest: false })), "noint");
  assert.equal(recState(status({ scored_count: 0 })), "uncalc");
  assert.equal(recState(status()), "list");
});

test("再計算の失敗表示", () => {
  const failed = rescoreErrorView(
    status({ rescore_status: "failed", rescore_error: "採点に失敗しました" }),
  );
  assert.equal(failed.title, "おすすめを再計算できませんでした");
  assert.equal(failed.code, "採点に失敗しました");
  const limited = rescoreErrorView(
    status({
      rescore_status: "failed",
      rescore_rate_limited: true,
      rescore_reset_text: "13:00",
    }),
  );
  assert.equal(limited.title, "AIの利用制限に達しました");
  assert.equal(
    limited.text,
    "時間をおいて再試行してください。解除予定: 13:00 ごろ。一覧は前回の計算結果のままです。",
  );
});

test("前後記事用の保存値は対象期間も復元する", async () => {
  const { parseRecNavContext } = await import("./recommend.ts");
  const f = { feed: "all", period: "all", min: "60", hideRead: false };
  assert.deepEqual(parseRecNavContext({ ...f, windowDays: 7 }), {
    filter: f,
    windowDays: 7,
  });
  assert.equal(parseRecNavContext({ ...f, windowDays: "x" })?.windowDays, 14);
  assert.equal(parseRecNavContext({}), null);
});
