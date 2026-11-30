// 興味情報の入力検証。backend/deep_tracker/api/interests.py と同じ規則で、送信前に入力欄の下へエラーを出す。
// React / DOM に依存しない純粋なロジックとして切り出し、node:test で検証する。

export const INTEREST_MAX_LENGTH = 500;
export const INTEREST_MAX_COUNT = 50;

/** 重複判定用。空白の連続（改行を含む）を1つにまとめ、大文字・小文字（全角を含む）を区別しない */
export function normalizeInterest(text: string): string {
  return text.trim().split(/\s+/).join(" ").toLowerCase();
}

/** 文字数。backend（Python の len）にそろえ、サロゲートペアを1文字と数える */
export function interestLength(text: string): number {
  return Array.from(text.trim()).length;
}

/**
 * 入力の検証エラーの文言を返す（問題なければ空文字）。
 * `selfId` は編集中の興味情報のID（重複判定から除き、件数上限は判定しない）。
 */
export function interestError(
  text: string,
  existing: { id: number; text: string }[],
  selfId: number | null = null,
): string {
  const t = text.trim();
  if (!t) return "興味情報を入力してください。";
  const len = interestLength(t);
  if (len > INTEREST_MAX_LENGTH) {
    return `${INTEREST_MAX_LENGTH}文字以内で入力してください（現在 ${len}文字）。`;
  }
  const key = normalizeInterest(t);
  if (
    existing.some((x) => x.id !== selfId && normalizeInterest(x.text) === key)
  ) {
    return "同じ内容の興味情報がすでにあります。";
  }
  if (selfId === null && existing.length >= INTEREST_MAX_COUNT) {
    return `登録できる興味情報は${INTEREST_MAX_COUNT}件までです。不要なものを削除してから追加してください。`;
  }
  return "";
}
