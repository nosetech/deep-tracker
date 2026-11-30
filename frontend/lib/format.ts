const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];

// デザインの fullD に合わせ、JST で「2026年10月19日（月）09:30」形式にする
export function formatFull(iso: string): string {
  const d = new Date(new Date(iso).getTime() + 9 * 3600000);
  const p2 = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}年${d.getUTCMonth() + 1}月${d.getUTCDate()}日（${WEEKDAYS[d.getUTCDay()]}）${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}`;
}

// デザインの shortD に合わせ、「今日 09:30」「昨日 09:30」「9/30 09:30」形式にする（端末のタイムゾーン）
export function formatShort(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  const p2 = (n: number) => String(n).padStart(2, "0");
  const hm = `${p2(d.getHours())}:${p2(d.getMinutes())}`;
  const dayKey = (x: Date) =>
    x.getFullYear() * 10000 + x.getMonth() * 100 + x.getDate();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (dayKey(d) === dayKey(now)) return `今日 ${hm}`;
  if (dayKey(d) === dayKey(yesterday)) return `昨日 ${hm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}
