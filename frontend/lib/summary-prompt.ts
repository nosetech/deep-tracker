// サマリ作成プロンプトの検証と、版どうしの行差分。
// React / DOM に依存しない純粋なロジックとして切り出し、node:test で検証する。
// 文字数の上限などの検証規則は backend/deep_tracker/api/summary_prompt.py と同じ。

export type DiffLine = {
  /** " " 変更なし / "+" 追加 / "-" 削除 */
  type: " " | "+" | "-";
  /** 旧テキストの行番号（追加行は null） */
  oldNo: number | null;
  /** 新テキストの行番号（削除行は null） */
  newNo: number | null;
  text: string;
};

export type DiffStat = { added: number; removed: number };

// LCS の表（旧行数 × 新行数）の上限。超える場合は行ごとの対応づけをやめ、全行を置き換えとして扱う
const MAX_LCS_CELLS = 4_000_000;

/** 文字数。backend（Python の len）にそろえ、サロゲートペアを1文字と数える */
export function promptLength(text: string): number {
  return Array.from(text.trim()).length;
}

/** 保存前の検証エラーの文言（問題なければ空文字）。`current` は現在の内容（同一内容の判定用） */
export function promptError(
  text: string,
  current: string,
  maxLength: number,
): string {
  const t = text.trim();
  if (!t) return "プロンプトを入力してください。";
  const len = promptLength(t);
  if (len > maxLength) {
    return `${maxLength.toLocaleString("en-US")}文字以内で入力してください（現在 ${len.toLocaleString("en-US")}文字）。`;
  }
  if (t === current.trim()) {
    return "現在のプロンプトと同じ内容のため、保存しませんでした。";
  }
  return "";
}

/** 行単位の差分（LCS）。前後の共通行は先に取り除いてから比較する */
export function lineDiff(before: string, after: string): DiffLine[] {
  const a = before.split("\n");
  const b = after.split("\n");

  let head = 0;
  while (head < a.length && head < b.length && a[head] === b[head]) head++;
  let tail = 0;
  while (
    tail < a.length - head &&
    tail < b.length - head &&
    a[a.length - 1 - tail] === b[b.length - 1 - tail]
  )
    tail++;

  const out: DiffLine[] = [];
  for (let i = 0; i < head; i++)
    out.push({ type: " ", oldNo: i + 1, newNo: i + 1, text: a[i] });

  const ma = a.slice(head, a.length - tail);
  const mb = b.slice(head, b.length - tail);
  const n = ma.length;
  const m = mb.length;
  const del = (i: number) =>
    out.push({ type: "-", oldNo: head + i + 1, newNo: null, text: ma[i] });
  const add = (j: number) =>
    out.push({ type: "+", oldNo: null, newNo: head + j + 1, text: mb[j] });

  if ((n + 1) * (m + 1) > MAX_LCS_CELLS) {
    for (let i = 0; i < n; i++) del(i);
    for (let j = 0; j < m; j++) add(j);
  } else {
    const lcs = Array.from({ length: n + 1 }, () => new Int32Array(m + 1));
    for (let i = n - 1; i >= 0; i--)
      for (let j = m - 1; j >= 0; j--)
        lcs[i][j] =
          ma[i] === mb[j]
            ? lcs[i + 1][j + 1] + 1
            : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (ma[i] === mb[j]) {
        out.push({
          type: " ",
          oldNo: head + i + 1,
          newNo: head + j + 1,
          text: ma[i],
        });
        i++;
        j++;
      } else if (lcs[i + 1][j] >= lcs[i][j + 1]) del(i++);
      else add(j++);
    }
    while (i < n) del(i++);
    while (j < m) add(j++);
  }

  for (let k = 0; k < tail; k++)
    out.push({
      type: " ",
      oldNo: a.length - tail + k + 1,
      newNo: b.length - tail + k + 1,
      text: a[a.length - tail + k],
    });
  return out;
}

export function diffStat(lines: DiffLine[]): DiffStat {
  return {
    added: lines.filter((l) => l.type === "+").length,
    removed: lines.filter((l) => l.type === "-").length,
  };
}
