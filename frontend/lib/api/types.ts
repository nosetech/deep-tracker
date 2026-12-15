// backend (FastAPI) のレスポンスに対応する型。backend/deep_tracker/api/ の pydantic モデルと揃える。

export type Feed = {
  id: number;
  name: string;
  url: string;
  enabled: boolean;
  fetch_interval_minutes: number | null;
  effective_fetch_interval_minutes: number;
  article_count: number;
  unread_count: number;
  created_at: string;
  last_fetched_at: string | null;
  last_fetch_ok: boolean | null;
  last_fetch_error: string | null;
  /** 所属グループ。null は未分類 */
  group_id: number | null;
};

export type FeedGroup = {
  id: number;
  name: string;
  position: number;
  created_at: string;
  feed_count: number;
  enabled_count: number;
  /** 有効なフィードのうち、最終取得が失敗したもの */
  error_count: number;
  unread_count: number;
};

/** グループ内の有効/無効を一括で変更した結果（変更したフィードのみ） */
export type BulkEnabledResult = {
  count: number;
  feed_ids: number[];
};

export type FeedUnreadCount = {
  feed_id: number;
  unread: number;
};

export type UnreadCounts = {
  total: number;
  feeds: FeedUnreadCount[];
};

/** 未読のおすすめ記事の件数（ナビのバッジ用） */
export type RecommendationUnreadCount = {
  total: number;
};

export type FetchResult = {
  added: number;
  feed: Feed;
};

export type BulkReadResult = {
  count: number;
  article_ids: number[];
};

/** 記事の言語判定の結果。other は翻訳の対象 */
export type ArticleLanguage = "ja" | "other";

export type ArticleListItem = {
  id: number;
  feed_id: number;
  feed_name: string;
  title: string;
  /** 日本語訳。未翻訳は null */
  title_ja: string | null;
  url: string | null;
  /** 翻訳済みなら日本語訳から作られる */
  excerpt: string | null;
  published_at: string | null;
  is_read: boolean;
  is_marked: boolean;
  language: ArticleLanguage;
  translated_at: string | null;
  /** おすすめのスコア。未採点は null */
  recommendation: Recommendation | null;
  /** この記事への調査指示の件数（失敗・キャンセルを含む） */
  investigation_count: number;
  /** 作成済みのissue（古い順） */
  investigation_issues: InvestigationIssue[];
};

/** 調査指示から作成済みのGitHub issue */
export type InvestigationIssue = {
  number: number;
  url: string;
};

export type InvestigationStatus =
  "drafting" | "drafted" | "creating" | "created" | "failed" | "cancelled";

/** 記事への調査指示（AIが作ったissueの案と、作成したissue） */
export type Investigation = {
  id: number;
  article_id: number;
  instruction: string;
  status: InvestigationStatus;
  draft_title: string | null;
  draft_body: string | null;
  issue_number: number | null;
  issue_url: string | null;
  error: string | null;
  /** 利用制限で失敗した */
  rate_limited: boolean;
  created_at: string;
  updated_at: string;
};

/** 記事の最新の翻訳ジョブ */
export type TranslationJob = {
  id: number;
  status: AiJobStatus;
  error: string | null;
  rate_limited: boolean;
};

export type AiJobStatus = "pending" | "running" | "succeeded" | "failed";

export type AiJob = {
  id: number;
  kind: string;
  status: AiJobStatus;
  error: string | null;
  rate_limited: boolean;
};

export type ArticleNeighbor = {
  id: number;
  title: string;
};

export type ArticleDetail = {
  id: number;
  feed_id: number;
  feed_name: string;
  title: string;
  url: string | null;
  content: string | null;
  published_at: string | null;
  fetched_at: string;
  is_read: boolean;
  read_at: string | null;
  is_marked: boolean;
  marked_at: string | null;
  language: ArticleLanguage;
  title_ja: string | null;
  content_ja: string | null;
  translated_at: string | null;
  /** 本文が長いため先頭のみ翻訳した */
  translation_truncated: boolean;
  translation_job: TranslationJob | null;
  /** 興味あり/なしのフィードバック（未設定は null） */
  feedback: ArticleFeedback | null;
  /** おすすめのスコア。未採点は null */
  recommendation: Recommendation | null;
  newer: ArticleNeighbor | null;
  older: ArticleNeighbor | null;
};

export type ArticleList = {
  items: ArticleListItem[];
  total: number;
  page: number;
  per_page: number;
};

export type MarkState = {
  id: number;
  is_marked: boolean;
  marked_at: string | null;
};

export type ReadState = {
  id: number;
  is_read: boolean;
  read_at: string | null;
};

export type ArticleQuery = {
  unread_only?: boolean;
  marked_only?: boolean;
  feed_id?: number;
  group_id?: number;
  since?: string;
  q?: string;
  page?: number;
  per_page?: number;
};

export type SummaryListItem = {
  id: number;
  kind: string;
  period_start: string;
  period_end: string;
  created_at: string;
  article_count: number;
  topic_count: number;
  /** null は「その他」のサマリ */
  summary_group_id: number | null;
  summary_group_name: string | null;
};

/** サマリ用グループ（ユーザーのデータ。設定ファイルでは扱わない） */
export type SummaryGroup = {
  id: number;
  name: string;
  position: number;
  created_at: string;
  /** 登録しているフィードグループ・単体フィード */
  feed_group_ids: number[];
  feed_ids: number[];
  feed_count: number;
};

/** 登録の重複（409 feed_conflict）で返る、重複したフィードと登録先 */
export type FeedConflict = {
  feed_id: number;
  feed_name: string;
  summary_group_id: number;
  summary_group_name: string;
};

export type SummarySource = {
  id: number;
  title: string;
  url: string | null;
  feed_name: string;
  published_at: string | null;
  is_read: boolean;
};

export type SummaryTopic = {
  title: string;
  summary: string;
  sources: SummarySource[];
};

export type SummaryDetail = SummaryListItem & {
  overview: string;
  topics: SummaryTopic[];
  new_since: { count: number; unread_count: number };
  is_latest: boolean;
};

export type GenerationState = {
  state: "idle" | "running" | "failed";
  job_id: number | null;
  step: number;
  period_start: string | null;
  article_count: number | null;
  error: string | null;
  rate_limited: boolean;
  reset_text: string | null;
};

export type AppConfig = {
  instance: string;
  version: string;
  /** 調査指示が有効か（設定 investigation.enabled） */
  investigation_enabled: boolean;
  /** 調査指示の投稿先（owner/name）。未設定は null */
  investigation_repository: string | null;
};

export type SummaryConfig = {
  interval: "daily" | "weekly" | "monthly";
  next_run_at: string;
};

/** 興味情報（ユーザーのデータ。設定ファイルでは扱わない） */
export type Interest = {
  id: number;
  text: string;
  created_at: string;
  updated_at: string;
};

/** サマリ作成プロンプト（基本部分）。ユーザーのデータとしてDBに保存する */
export type SummaryPrompt = {
  body: string;
  /** 履歴が0件で、同梱のデフォルトを使っている */
  is_default: boolean;
  version_id: number | null;
  updated_at: string | null;
  default_body: string;
  /** システムが固定で付与する出力形式の指示（読み取り専用） */
  output_format: string;
  max_length: number;
};

export type SummaryPromptVersion = {
  id: number;
  body: string;
  created_at: string;
};

export type FeedbackValue = "interested" | "not_interested";

/** 記事の現在のフィードバック */
export type ArticleFeedback = {
  id: number;
  value: FeedbackValue;
  created_at: string;
  /** 判定日時 */
  updated_at: string;
};

/** PUT /articles/{id}/feedback の応答 */
export type FeedbackState = {
  id: number;
  feedback: ArticleFeedback | null;
};

/** フィードバック履歴の1件。タイトル・URL・フィード名はフィードバック時点のスナップショット */
export type FeedbackItem = {
  id: number;
  /** 記事が保存期間などで削除済みなら null */
  article_id: number | null;
  value: FeedbackValue;
  created_at: string;
  /** 判定日時 */
  updated_at: string;
  article_title: string;
  /** 日本語訳（未翻訳なら null） */
  article_title_ja: string | null;
  article_url: string | null;
  feed_name: string;
};

export type FeedbackList = {
  items: FeedbackItem[];
  /** 絞り込み後の件数 */
  total: number;
  page: number;
  per_page: number;
  /** 絞り込み前の判定別の件数 */
  counts: { all: number; interested: number; not_interested: number };
};

/** 記事のおすすめスコア（0〜100）とAIの理由 */
export type Recommendation = {
  score: number;
  reason: string;
  /** 採点後に興味情報・フィードバックが変わった（古い）スコアか */
  stale: boolean;
};

/** おすすめ一覧の1件。ArticleListItem の recommendation の代わりにスコアを直接持つ */
export type RecommendedArticle = Omit<ArticleListItem, "recommendation"> & {
  score: number;
  reason: string;
  scored_at: string;
  stale: boolean;
};

export type RecommendationList = {
  items: RecommendedArticle[];
  total: number;
  limit: number;
  offset: number;
};

export type RescoreStatus = "none" | "pending" | "running" | "failed";

export type RecommendationStatus = {
  last_scored_at: string | null;
  scored_count: number;
  stale_count: number;
  rescore_status: RescoreStatus;
  /** 興味情報またはフィードバックがあるか */
  has_interest: boolean;
  enabled: boolean;
  min_score: number;
  /** 採点の対象期間（直近N日） */
  window_days: number;
  /** 直近の再計算のジョブID（失敗表示を閉じた記録に使う） */
  rescore_job_id: number | null;
  /** 直近の再計算で採点の対象にした記事数 */
  rescore_article_count: number | null;
  rescore_error: string | null;
  rescore_rate_limited: boolean;
  rescore_reset_text: string | null;
};

export type RecommendationQuery = {
  unread_only?: boolean;
  feed_id?: number;
  group_id?: number;
  since?: string;
  min_score?: number;
  limit?: number;
  offset?: number;
};

/** おすすめの並び順（スコアの高い順）での前後の記事 */
export type RecommendationNeighbors = {
  higher: ArticleNeighbor | null;
  lower: ArticleNeighbor | null;
};
