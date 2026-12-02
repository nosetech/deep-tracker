// おすすめ画面・スコアバッジの表示ロジック。
// React / DOM に依存しない純粋なロジックとして切り出し、node:test で検証する。

import type { RecommendationQuery, RecommendationStatus } from "./api/types";
import { feedFilterQuery, parseFeedFilter } from "./feed-groups.ts";

/** 1回に読み込む件数（デザインの REC_PAGE） */
export const REC_PAGE = 8;

export type ScoreTier = "strong" | "mid" | "low";

/** 段階のしきい値: 80以上=強く関連、60〜79=関連あり、それ未満=関連低め */
export function scoreTier(score: number): ScoreTier {
  return score >= 80 ? "strong" : score >= 60 ? "mid" : "low";
}

export const TIER_LABEL: Record<ScoreTier, string> = {
  strong: "強く関連",
  mid: "関連あり",
  low: "関連低め",
};

/** 読み上げ・ツールチップ用の名前 */
export function scoreAria(score: number, stale: boolean): string {
  return `おすすめ度 ${score}点・${TIER_LABEL[scoreTier(score)]}${stale ? "（古いスコア）" : ""}`;
}

export type RecPeriod = "all" | "1" | "3" | "7";

/** min は "all"（すべて）または下限の点数 */
export type RecFilter = {
  feed: string;
  period: RecPeriod;
  min: string;
  hideRead: boolean;
};

const PERIODS: readonly string[] = ["all", "1", "3", "7"];
const BASE_MINS = [60, 70, 80];

/** スコア下限の選択肢。設定の下限（既定60）が固定の選択肢に無ければ加える */
export function minOptions(defaultMin: number): number[] {
  return [...new Set([...BASE_MINS, defaultMin])]
    .filter((n) => n > 0)
    .sort((a, b) => a - b);
}

export function defaultRecFilter(defaultMin: number): RecFilter {
  return {
    feed: "all",
    period: "all",
    min: defaultMin > 0 ? String(defaultMin) : "all",
    hideRead: false,
  };
}

export function isRecFilterActive(f: RecFilter, defaultMin: number): boolean {
  const d = defaultRecFilter(defaultMin);
  return (
    f.feed !== d.feed ||
    f.period !== d.period ||
    f.min !== d.min ||
    f.hideRead !== d.hideRead
  );
}

/** sessionStorage の保存値の検証。壊れていれば null */
export function parseRecFilter(raw: unknown): RecFilter | null {
  if (typeof raw !== "object" || raw === null) return null;
  const r = raw as Record<string, unknown>;
  if (
    typeof r.feed !== "string" ||
    !parseFeedFilter(r.feed) ||
    typeof r.period !== "string" ||
    !PERIODS.includes(r.period) ||
    typeof r.min !== "string" ||
    !(r.min === "all" || /^\d{1,3}$/.test(r.min)) ||
    typeof r.hideRead !== "boolean"
  )
    return null;
  return {
    feed: r.feed,
    period: r.period as RecPeriod,
    min: r.min,
    hideRead: r.hideRead,
  };
}

/** 一覧の取得条件。期間「すべて」は対象期間（直近N日）。期間は取得のたびに現在時刻から算出する */
export function buildRecQuery(
  f: RecFilter,
  windowDays: number,
  now: number = Date.now(),
): RecommendationQuery {
  const days = f.period === "all" ? windowDays : Number(f.period);
  return {
    ...feedFilterQuery(f.feed),
    since: new Date(now - days * 86400000).toISOString(),
    min_score: f.min === "all" ? 0 : Number(f.min),
    unread_only: f.hideRead || undefined,
  };
}

/** 「最終計算 9/30 09:12」。未計算は「未計算」 */
export function lastScoredLabel(iso: string | null): string {
  if (!iso) return "未計算";
  const d = new Date(iso);
  return `最終計算 ${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export type RecState = "disabled" | "noint" | "uncalc" | "list";

/** 画面の状態。該当なし（nomatch）は一覧の取得結果で判断する */
export function recState(s: RecommendationStatus): RecState {
  if (!s.enabled) return "disabled";
  if (!s.has_interest) return "noint";
  if (s.scored_count === 0) return "uncalc";
  return "list";
}

export function isRescoreRunning(s: RecommendationStatus): boolean {
  return s.rescore_status === "pending" || s.rescore_status === "running";
}

export type RescoreErrorView = { title: string; text: string; code: string };

/** 再計算の失敗表示（エラーボックス）の文言 */
export function rescoreErrorView(s: RecommendationStatus): RescoreErrorView {
  if (s.rescore_rate_limited) {
    return {
      title: "AIの利用制限に達しました",
      text: `時間をおいて再試行してください。${
        s.rescore_reset_text ? `解除予定: ${s.rescore_reset_text} ごろ。` : ""
      }一覧は前回の計算結果のままです。`,
      code: "rate_limited",
    };
  }
  return {
    title: "おすすめを再計算できませんでした",
    text: "一覧は前回の計算結果のままです。時間をおいて再試行してください。",
    code: s.rescore_error ?? "recommend_failed",
  };
}

/** 「さらに読み込む（残り N件）」 */
export function moreLabel(rest: number): string {
  return `さらに読み込む（残り ${rest}件）`;
}

/** おすすめ画面の条件の保存先（sessionStorage）。記事詳細の前後記事でも使う */
export const REC_FILTER_STORAGE_KEY = "deep-tracker:recommend-filter";

export type RecNavContext = { filter: RecFilter; windowDays: number };

/** 保存値（条件＋対象期間）の検証 */
export function parseRecNavContext(raw: unknown): RecNavContext | null {
  const filter = parseRecFilter(raw);
  if (!filter) return null;
  const w = (raw as { windowDays?: unknown }).windowDays;
  return {
    filter,
    windowDays: typeof w === "number" && w > 0 ? w : 14,
  };
}
