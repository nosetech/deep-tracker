import { scoreAria, scoreTier, TIER_LABEL } from "@/lib/recommend";

// おすすめのきらめき（ナビのアイコンの大きい方の星）
function SparkIcon({ size }: { size: number }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      stroke="none"
    >
      <path d="M12 3.5l1.8 4.9 4.9 1.8-4.9 1.8L12 16.9l-1.8-4.9-4.9-1.8 4.9-1.8z" />
    </svg>
  );
}

export function ClockIcon({
  size,
  strokeWidth = 2,
}: {
  size: number;
  strokeWidth?: number;
}) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
    >
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3 2" />
    </svg>
  );
}

function toneClass(score: number, stale: boolean): string {
  // 古いスコアは破線の枠・白抜き（色に頼らず時計アイコンも付ける）
  return `sc-${scoreTier(score)}${stale ? " is-stale" : ""}`;
}

type Props = { score: number; stale: boolean };

/** おすすめ一覧の大きいバッジ（数値＋段階名） */
export function ScoreBadgeLarge({ score, stale }: Props) {
  const aria = scoreAria(score, stale);
  return (
    <span
      role="img"
      aria-label={aria}
      title={aria}
      className={`sc-badge-lg ${toneClass(score, stale)}`}
    >
      <span className="sc-badge-lg-num">{score}</span>
      <span className="sc-badge-lg-tier">{TIER_LABEL[scoreTier(score)]}</span>
      {stale && (
        <span className="sc-badge-lg-stale" aria-hidden="true">
          <ClockIcon size={11} strokeWidth={2.4} />
        </span>
      )}
    </span>
  );
}

/** 記事一覧のメタ行の小さいバッジ。ホバーで理由を出す */
export function ScoreBadgeSmall({
  score,
  stale,
  reason,
}: Props & { reason: string }) {
  const aria = scoreAria(score, stale);
  return (
    <span
      role="img"
      aria-label={aria}
      title={`${aria}\n${reason}`}
      className={`sc-badge-sm ${toneClass(score, stale)}`}
    >
      <SparkIcon size={10} />
      {score}
      {stale && <ClockIcon size={10} strokeWidth={2.4} />}
    </span>
  );
}

/** 記事詳細のおすすめカード（中型バッジ＋理由） */
export function RecommendationCard({
  score,
  stale,
  reason,
}: Props & { reason: string }) {
  const aria = scoreAria(score, stale);
  return (
    <div className="det-rec">
      <div className="det-rec-head">
        <span
          role="img"
          aria-label={aria}
          title={aria}
          className={`sc-badge-md ${toneClass(score, stale)}`}
        >
          <SparkIcon size={12} />
          <strong>{score}</strong>
          <span className="sc-badge-md-tier">
            {TIER_LABEL[scoreTier(score)]}
          </span>
          {stale && <ClockIcon size={12} strokeWidth={2.2} />}
        </span>
        <span className="det-rec-label">AIによるおすすめ度</span>
      </div>
      <p className="det-rec-reason">{reason}</p>
      {stale && (
        <div className="det-rec-stale">
          <ClockIcon size={13} />
          興味情報の更新前のスコアです
        </div>
      )}
    </div>
  );
}
