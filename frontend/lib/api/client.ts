import type {
  AiJob,
  AppConfig,
  ArticleDetail,
  ArticleList,
  ArticleQuery,
  BulkEnabledResult,
  BulkReadResult,
  Feed,
  FeedbackItem,
  FeedbackList,
  FeedbackState,
  FeedbackValue,
  FeedConflict,
  FeedGroup,
  FetchResult,
  GenerationState,
  Interest,
  Investigation,
  MarkState,
  ReadState,
  RecommendationList,
  RecommendationNeighbors,
  RecommendationQuery,
  RecommendationStatus,
  SummaryConfig,
  SummaryPrompt,
  SummaryPromptVersion,
  SummaryDetail,
  SummaryGroup,
  SummaryListItem,
  UnreadCounts,
  RecommendationUnreadCount,
} from "./types";

// ブラウザは常に Next.js 経由（/api/* → backend へ中継）でアクセスする
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code?: string,
    // fetch_failed のとき: http_status / timeout / connect と、HTTPステータス
    readonly reason?: string,
    readonly httpStatus?: number | null,
    // feed_conflict のとき: 重複したフィードと登録先のサマリ用グループ
    readonly conflicts?: FeedConflict[],
  ) {
    super(message);
  }
}

function toParams(query: Record<string, unknown>): string {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

/** サマリ用グループのクエリ。null・未指定は「その他」 */
function groupQuery(summaryGroupId?: number | null): string {
  return toParams({ summary_group_id: summaryGroupId ?? undefined });
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!res.ok) {
    let code: string | undefined;
    let reason: string | undefined;
    let httpStatus: number | null | undefined;
    let conflicts: FeedConflict[] | undefined;
    let message = `API error: ${res.status} ${path}`;
    try {
      const body = await res.json();
      if (body?.detail?.code) code = body.detail.code;
      if (typeof body?.detail?.reason === "string") reason = body.detail.reason;
      if (typeof body?.detail?.http_status === "number")
        httpStatus = body.detail.http_status;
      if (Array.isArray(body?.detail?.conflicts))
        conflicts = body.detail.conflicts as FeedConflict[];
      if (typeof body?.detail?.message === "string")
        message = body.detail.message;
      else if (typeof body?.detail === "string") message = body.detail;
    } catch {
      // 本文なし・JSON以外はステータスのみで扱う
    }
    throw new ApiError(
      res.status,
      message,
      code,
      reason,
      httpStatus,
      conflicts,
    );
  }
  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export const api = {
  listFeeds: () => request<Feed[]>("/feeds"),
  createFeed: (url: string, groupId: number | null = null) =>
    request<Feed>("/feeds", {
      method: "POST",
      body: JSON.stringify({ url, group_id: groupId }),
    }),
  updateFeed: (
    id: number,
    body: {
      name?: string;
      url?: string;
      fetch_interval_minutes?: number | null;
      enabled?: boolean;
      group_id?: number | null;
    },
  ) =>
    request<Feed>(`/feeds/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteFeed: (id: number) =>
    request<void>(`/feeds/${id}`, { method: "DELETE" }),
  fetchFeed: (id: number) =>
    request<FetchResult>(`/feeds/${id}/fetch`, { method: "POST" }),
  markFeedRead: (id: number) =>
    request<BulkReadResult>(`/feeds/${id}/mark-read`, { method: "POST" }),
  listFeedGroups: () => request<FeedGroup[]>("/feed-groups"),
  createFeedGroup: (name: string) =>
    request<FeedGroup>("/feed-groups", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  renameFeedGroup: (id: number, name: string) =>
    request<FeedGroup>(`/feed-groups/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  deleteFeedGroup: (id: number) =>
    request<void>(`/feed-groups/${id}`, { method: "DELETE" }),
  /** id が null のときは未分類のフィードが対象 */
  markFeedGroupRead: (id: number | null) =>
    request<BulkReadResult>(`/feed-groups/${id ?? "ungrouped"}/mark-read`, {
      method: "POST",
    }),
  setFeedGroupEnabled: (id: number | null, enabled: boolean) =>
    request<BulkEnabledResult>(`/feed-groups/${id ?? "ungrouped"}/enabled`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  markUnread: (articleIds: number[]) =>
    request<BulkReadResult>("/articles/mark-unread", {
      method: "POST",
      body: JSON.stringify({ article_ids: articleIds }),
    }),
  listArticles: (query: ArticleQuery) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== "") params.set(k, String(v));
    }
    return request<ArticleList>(`/articles?${params}`);
  },
  getArticle: (
    id: number,
    opts: { unreadOnly?: boolean; markedOnly?: boolean } = {},
  ) => {
    const params = new URLSearchParams();
    if (opts.unreadOnly) params.set("unread_only", "true");
    if (opts.markedOnly) params.set("marked_only", "true");
    const qs = params.toString();
    return request<ArticleDetail>(`/articles/${id}${qs ? `?${qs}` : ""}`);
  },
  setArticleRead: (id: number, isRead: boolean) =>
    request<ReadState>(`/articles/${id}/read`, {
      method: "PATCH",
      body: JSON.stringify({ is_read: isRead }),
    }),
  setArticleMarked: (id: number, isMarked: boolean) =>
    request<MarkState>(`/articles/${id}/mark`, {
      method: "PATCH",
      body: JSON.stringify({ is_marked: isMarked }),
    }),
  /** 記事のフィードバックを設定する。null で取り消し */
  setArticleFeedback: (id: number, value: FeedbackValue | null) =>
    request<FeedbackState>(`/articles/${id}/feedback`, {
      method: "PUT",
      body: JSON.stringify({ value }),
    }),
  translateArticle: (id: number) =>
    request<{ job_id: number }>(`/articles/${id}/translate`, {
      method: "POST",
    }),
  listInvestigations: (articleId: number) =>
    request<Investigation[]>(`/articles/${articleId}/investigations`),
  /** 計画作成は完了まで待つ。signal を abort すると接続が切れ、バックエンドが計画作成を中断する */
  createInvestigation: (
    articleId: number,
    instruction: string,
    signal?: AbortSignal,
  ) =>
    request<Investigation>(`/articles/${articleId}/investigations`, {
      method: "POST",
      body: JSON.stringify({ instruction }),
      signal,
    }),
  cancelInvestigation: (id: number) =>
    request<Investigation>(`/investigations/${id}/cancel`, { method: "POST" }),
  approveInvestigation: (id: number, title: string, body: string) =>
    request<Investigation>(`/investigations/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ title, body }),
    }),
  deleteInvestigation: (id: number) =>
    request<void>(`/investigations/${id}`, { method: "DELETE" }),
  getAiJob: (id: number) => request<AiJob>(`/ai-jobs/${id}`),
  getUnreadCounts: () => request<UnreadCounts>("/articles/unread-counts"),
  listSummaries: (summaryGroupId?: number | null) =>
    request<SummaryListItem[]>(`/summaries${groupQuery(summaryGroupId)}`),
  getSummary: (id: number) => request<SummaryDetail>(`/summaries/${id}`),
  getLatestSummary: (summaryGroupId?: number | null) =>
    request<SummaryDetail>(`/summaries/latest${groupQuery(summaryGroupId)}`),
  getConfig: () => request<AppConfig>("/config"),
  getSummaryConfig: () => request<SummaryConfig>("/summaries/config"),
  getGeneration: (dismissed?: number | null, summaryGroupId?: number | null) =>
    request<GenerationState>(
      `/summaries/generation${toParams({
        summary_group_id: summaryGroupId ?? undefined,
        dismissed: dismissed || undefined,
      })}`,
    ),
  generateSummary: (summaryGroupId?: number | null) =>
    request<GenerationState>(
      `/summaries/generate${groupQuery(summaryGroupId)}`,
      { method: "POST" },
    ),
  listSummaryGroups: () => request<SummaryGroup[]>("/summary-groups"),
  createSummaryGroup: (name: string) =>
    request<SummaryGroup>("/summary-groups", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  renameSummaryGroup: (id: number, name: string) =>
    request<SummaryGroup>(`/summary-groups/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  deleteSummaryGroup: (id: number) =>
    request<void>(`/summary-groups/${id}`, { method: "DELETE" }),
  /** 登録しているフィードグループ・フィードをまとめて置き換える */
  setSummaryGroupMembers: (
    id: number,
    members: { feed_group_ids: number[]; feed_ids: number[] },
  ) =>
    request<SummaryGroup>(`/summary-groups/${id}/members`, {
      method: "PUT",
      body: JSON.stringify(members),
    }),
  getSummaryPrompt: () => request<SummaryPrompt>("/summary-prompt"),
  saveSummaryPrompt: (body: string) =>
    request<SummaryPrompt>("/summary-prompt", {
      method: "PUT",
      body: JSON.stringify({ body }),
    }),
  listSummaryPromptVersions: () =>
    request<SummaryPromptVersion[]>("/summary-prompt/versions"),
  listInterests: () => request<Interest[]>("/interests"),
  createInterest: (text: string) =>
    request<Interest>("/interests", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  updateInterest: (id: number, text: string) =>
    request<Interest>(`/interests/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ text }),
    }),
  deleteInterest: (id: number) =>
    request<void>(`/interests/${id}`, { method: "DELETE" }),
  listFeedbacks: (
    query: { value?: FeedbackValue; page?: number; per_page?: number } = {},
  ) => {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined) params.set(k, String(v));
    }
    const qs = params.toString();
    return request<FeedbackList>(`/feedbacks${qs ? `?${qs}` : ""}`);
  },
  /** 履歴からの取り消し。削除した履歴を返す（restoreFeedback に渡すと元に戻せる） */
  deleteFeedback: (id: number) =>
    request<FeedbackItem>(`/feedbacks/${id}`, { method: "DELETE" }),
  restoreFeedback: (item: FeedbackItem) =>
    request<FeedbackItem>("/feedbacks", {
      method: "POST",
      body: JSON.stringify({
        article_id: item.article_id,
        value: item.value,
        created_at: item.created_at,
        updated_at: item.updated_at,
        article_title: item.article_title,
        article_title_ja: item.article_title_ja,
        article_url: item.article_url,
        feed_name: item.feed_name,
      }),
    }),
  listRecommendations: (query: RecommendationQuery) =>
    request<RecommendationList>(`/recommendations${toParams(query)}`),
  getRecommendationUnreadCount: () =>
    request<RecommendationUnreadCount>("/recommendations/unread-count"),
  getRecommendationStatus: () =>
    request<RecommendationStatus>("/recommendations/status"),
  /** 再計算を開始する（バックグラウンドのジョブ）。状態は getRecommendationStatus で確認する */
  rescoreRecommendations: () =>
    request<{ job_ids: number[] }>("/recommendations/rescore", {
      method: "POST",
    }),
  getRecommendationNeighbors: (id: number, query: RecommendationQuery) =>
    request<RecommendationNeighbors>(
      `/recommendations/${id}/neighbors${toParams(query)}`,
    ),
};
