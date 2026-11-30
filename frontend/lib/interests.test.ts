import assert from "node:assert/strict";
import { test } from "node:test";

import {
  INTEREST_MAX_COUNT,
  interestError,
  interestLength,
  normalizeInterest,
} from "./interests.ts";

const list = (...texts: string[]) =>
  texts.map((text, i) => ({ id: i + 1, text }));

test("空白のみは未入力として扱う", () => {
  assert.equal(interestError("  \n ", []), "興味情報を入力してください。");
});

test("前後の空白を除いて500文字を超えるとエラー", () => {
  assert.equal(interestError(` ${"あ".repeat(500)} `, []), "");
  assert.equal(
    interestError("あ".repeat(501), []),
    "500文字以内で入力してください（現在 501文字）。",
  );
});

test("サロゲートペアは1文字と数える", () => {
  assert.equal(interestLength("𩸽".repeat(3)), 3);
});

test("重複は空白の連続と大文字・小文字を無視して判定する", () => {
  assert.equal(
    normalizeInterest("  AWS  Lambda\nの更新 "),
    "aws lambda の更新",
  );
  assert.equal(
    interestError("aws lambda の更新", list("AWS  Lambda\nの更新")),
    "同じ内容の興味情報がすでにあります。",
  );
});

test("編集中の自分自身は重複として扱わない", () => {
  assert.equal(interestError("AWS", list("aws"), 1), "");
  assert.equal(
    interestError("AWS", list("aws", "GCP"), 2),
    "同じ内容の興味情報がすでにあります。",
  );
});

test("追加時のみ件数の上限を判定する", () => {
  const full = list(
    ...Array.from({ length: INTEREST_MAX_COUNT }, (_, i) => `t${i}`),
  );
  assert.equal(
    interestError("新しい興味", full),
    "登録できる興味情報は50件までです。不要なものを削除してから追加してください。",
  );
  assert.equal(interestError("新しい興味", full, 1), "");
});
