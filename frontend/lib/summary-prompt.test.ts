import assert from "node:assert/strict";
import { test } from "node:test";

import {
  diffStat,
  lineDiff,
  promptError,
  promptLength,
} from "./summary-prompt.ts";

test("同一内容の差分は全行が変更なし", () => {
  const d = lineDiff("a\nb", "a\nb");
  assert.deepEqual(
    d.map((l) => l.type),
    [" ", " "],
  );
  assert.deepEqual(diffStat(d), { added: 0, removed: 0 });
});

test("追加・削除・変更を行番号つきで返す", () => {
  const d = lineDiff("a\nb\nc\nd", "a\nB\nc\nd\ne");
  assert.deepEqual(
    d.map((l) => `${l.type}${l.oldNo ?? ""}/${l.newNo ?? ""}:${l.text}`),
    [" 1/1:a", "-2/:b", "+/2:B", " 3/3:c", " 4/4:d", "+/5:e"],
  );
  assert.deepEqual(diffStat(d), { added: 2, removed: 1 });
});

test("空のテキストとの差分は全行が追加・削除になる", () => {
  assert.deepEqual(diffStat(lineDiff("", "x\ny")), { added: 2, removed: 1 });
  assert.deepEqual(diffStat(lineDiff("x\ny", "")), { added: 1, removed: 2 });
});

test("行数が非常に多くても全行置き換えとして返る", () => {
  const a = Array.from({ length: 3000 }, (_, i) => `a${i}`).join("\n");
  const b = Array.from({ length: 3000 }, (_, i) => `b${i}`).join("\n");
  assert.deepEqual(diffStat(lineDiff(a, b)), { added: 3000, removed: 3000 });
});

test("空は入力を促すエラー", () => {
  assert.equal(
    promptError(" \n", "x", 20000),
    "プロンプトを入力してください。",
  );
});

test("上限超過は文字数つきのエラー、サロゲートペアは1文字", () => {
  assert.equal(promptLength("𩸽𩸽"), 2);
  assert.equal(
    promptError("あ".repeat(21), "x", 20),
    "20文字以内で入力してください（現在 21文字）。",
  );
  assert.equal(promptError("あ".repeat(20), "x", 20), "");
});

test("現在の内容と同じ（前後の空白を除く）はエラー", () => {
  assert.equal(
    promptError("abc\n", " abc", 100),
    "現在のプロンプトと同じ内容のため、保存しませんでした。",
  );
});
