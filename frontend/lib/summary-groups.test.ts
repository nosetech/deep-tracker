import assert from "node:assert/strict";
import { test } from "node:test";

import {
  newSinceFilter,
  otherFeeds,
  ownerOf,
  parseCollapsed,
  resolveTab,
  groupFeeds,
  sortSummaryGroups,
  tabGroupId,
} from "./summary-groups.ts";

const feeds = [
  { id: 1, group_id: 10 },
  { id: 2, group_id: 10 },
  { id: 3, group_id: null },
  { id: 4, group_id: null },
];
const cloud = { id: 1, name: "クラウド", feed_group_ids: [10], feed_ids: [] };
const dev = { id: 2, name: "開発", feed_group_ids: [], feed_ids: [3] };

test("対象フィードはフィードグループ経由と直接登録の和集合（重複は1回）", () => {
  const g = { id: 5, name: "x", feed_group_ids: [10], feed_ids: [1, 3] };
  assert.deepEqual(
    groupFeeds(g, feeds).map((f) => f.id),
    [1, 2, 3],
  );
});

test("所属先と「その他」を求める", () => {
  assert.equal(ownerOf([cloud, dev], feeds[0], null, feeds), cloud);
  assert.equal(ownerOf([cloud, dev], feeds[0], 1, feeds), null);
  assert.deepEqual(
    otherFeeds([cloud, dev], feeds).map((f) => f.id),
    [4],
  );
});

test("グループは名前順に並べる", () => {
  assert.deepEqual(
    sortSummaryGroups([dev, cloud]).map((g) => g.id),
    [1, 2],
  );
});

test("存在しないタブは「その他」に戻す", () => {
  assert.equal(resolveTab([cloud], "1"), "1");
  assert.equal(resolveTab([cloud, dev], "other"), "other");
  // 未選択・削除済みのタブは、名前順で先頭のグループにする
  assert.equal(resolveTab([dev, cloud], null), "1");
  assert.equal(resolveTab([cloud, dev], "9"), "1");
  assert.equal(resolveTab([], null), "other");
  assert.equal(resolveTab([], "1"), "other");
  assert.equal(tabGroupId("other"), null);
  assert.equal(tabGroupId("2"), 2);
});

test("新着から記事一覧への絞り込みは1つに絞れるときだけ", () => {
  assert.equal(newSinceFilter(cloud, []), "g:10");
  assert.equal(newSinceFilter(dev, []), "3");
  assert.equal(newSinceFilter({ ...cloud, feed_ids: [3] }, []), "all");
  assert.equal(newSinceFilter(null, [feeds[3]]), "4");
  assert.equal(newSinceFilter(null, feeds), "all");
});

test("折りたたみの保存値は検証する", () => {
  assert.deepEqual([...parseCollapsed('["other","3","x"]')], ["other", "3"]);
  assert.equal(parseCollapsed("{").size, 0);
  assert.equal(parseCollapsed(null).size, 0);
});
