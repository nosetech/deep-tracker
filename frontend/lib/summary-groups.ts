// サマリ用グループの所属解決・並び順・タブ・記事一覧の絞り込み値。
// React / DOM に依存しない純粋なロジックとして切り出し、node:test で検証する。

import { groupFilterValue } from "./feed-groups.ts";

type FeedLike = { id: number; group_id: number | null };
type SummaryGroupLike = {
  id: number;
  name: string;
  feed_group_ids: number[];
  feed_ids: number[];
};

/** 「その他」のタブ・セクションのキー */
export const OTHER_KEY = "other";

/** サマリ用グループを名前順（日本語の照合順）に並べる */
export function sortSummaryGroups<G extends { id: number; name: string }>(
  groups: G[],
): G[] {
  return [...groups].sort(
    (a, b) => a.name.localeCompare(b.name, "ja") || a.id - b.id,
  );
}

/** サマリ用グループの対象フィード = 直接登録したフィード ∪ 登録したフィードグループに属するフィード */
export function groupFeeds<F extends FeedLike>(
  group: SummaryGroupLike,
  feeds: F[],
): F[] {
  return feeds.filter(
    (f) =>
      group.feed_ids.includes(f.id) ||
      (f.group_id !== null && group.feed_group_ids.includes(f.group_id)),
  );
}

/** フィードが属する、`exceptId` 以外のサマリ用グループ（無ければ null） */
export function ownerOf<G extends SummaryGroupLike>(
  groups: G[],
  feed: FeedLike,
  exceptId: number | null,
  feeds: FeedLike[],
): G | null {
  return (
    groups.find(
      (g) =>
        g.id !== exceptId && groupFeeds(g, feeds).some((f) => f.id === feed.id),
    ) ?? null
  );
}

/** どのサマリ用グループにも属さないフィード（「その他」の対象） */
export function otherFeeds<F extends FeedLike, G extends SummaryGroupLike>(
  groups: G[],
  feeds: F[],
): F[] {
  return feeds.filter((f) => ownerOf(groups, f, null, feeds) === null);
}

/**
 * 表示するタブを決める。選択中のタブが有効ならそれ、無効（未選択・削除済み）なら
 * 名前順で先頭のグループ。グループが無いときは「その他」。
 */
export function resolveTab(
  groups: { id: number; name: string }[],
  tab: string | null,
): string {
  if (tab === OTHER_KEY && groups.length === 0) return OTHER_KEY;
  if (
    tab !== null &&
    (tab === OTHER_KEY || groups.some((g) => String(g.id) === tab))
  )
    return tab;
  const first = sortSummaryGroups(groups)[0];
  return first ? String(first.id) : OTHER_KEY;
}

export function tabGroupId(tab: string): number | null {
  return tab === OTHER_KEY ? null : Number(tab);
}

/**
 * 「このサマリ以降の新着」から記事一覧へ移るときの、フィード絞り込みの値。
 * 一覧の絞り込みは1つのフィードか1つのグループしか指定できないため、
 * 対象がそれに当たる場合だけ絞り、それ以外は "all"。
 */
export function newSinceFilter(
  group: SummaryGroupLike | null,
  targetFeeds: FeedLike[],
): string {
  if (group === null) {
    return targetFeeds.length === 1 ? String(targetFeeds[0].id) : "all";
  }
  if (group.feed_group_ids.length === 1 && group.feed_ids.length === 0) {
    return groupFilterValue(group.feed_group_ids[0]);
  }
  if (group.feed_group_ids.length === 0 && group.feed_ids.length === 1) {
    return String(group.feed_ids[0]);
  }
  return "all";
}

/** 折りたたみ状態の保存キー（localStorage） */
export const COLLAPSED_STORAGE_KEY = "deep-tracker:summary-groups-collapsed";

export function parseCollapsed(raw: string | null | undefined): Set<string> {
  if (typeof raw !== "string") return new Set();
  try {
    const v: unknown = JSON.parse(raw);
    if (Array.isArray(v)) {
      return new Set(
        v.filter(
          (x): x is string => typeof x === "string" && /^(other|\d+)$/.test(x),
        ),
      );
    }
  } catch {
    // 壊れたJSONは既定（すべて展開）に戻す
  }
  return new Set();
}
