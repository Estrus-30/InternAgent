// 本机 API 客户端（R7）。默认指向 Python API（127.0.0.1:8765）。
export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8765";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  if (!/^http:\/\/(?:127\.0\.0\.1|localhost):\d{1,5}$/.test(API_BASE) ||
      typeof window === "undefined" || !["localhost", "127.0.0.1"].includes(window.location.hostname)) {
    throw new ApiError(403, "真实模式仅允许在本机访问，请从 InternAgent 启动看板。");
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    /* 空响应体 */
  }
  if (!response.ok) {
    const message =
      (data as { error?: string })?.error || `请求失败（${response.status}）`;
    throw new ApiError(response.status, message);
  }
  return data as T;
}

export const api = {
  // 公开岗位（只读，字段白名单）
  jobs: (params: Record<string, string | number> = {}) => {
    const qs = new URLSearchParams(
      Object.entries(params).map(([k, v]) => [k, String(v)]),
    ).toString();
    return request<import("./types").JobListResponse>(`/api/jobs${qs ? `?${qs}` : ""}`);
  },
  job: (jobId: string) =>
    request<import("./types").PublicJob>(`/api/jobs/${jobId}`),
  privateJob: (jobId: string) =>
    request<import("./types").PrivateJob>(`/api/private/jobs/${jobId}`),
  privateJobs: (params: Record<string, string | number> = {}) => {
    const qs = new URLSearchParams(
      Object.entries(params).map(([k, v]) => [k, String(v)]),
    ).toString();
    return request<import("./types").PrivateJobListResponse>(`/api/private/jobs${qs ? `?${qs}` : ""}`);
  },

  // 私人决策 / 队列
  setDecision: (jobId: string, changes: object) =>
    request<{ decision: unknown }>(`/api/decisions/${jobId}`, {
      method: "POST",
      body: JSON.stringify(changes),
    }),
  preparation: (jobId: string) =>
    request<{ resumes: string[]; problem: string; manual_form?: boolean; manual_only?: boolean; manual_url?: string }>(`/api/private/jobs/${jobId}/preparation`),
  queueAdd: (jobId: string, resume_path = "", resume_filename = "", manual_fit = "", reviewed = false, manual = false) =>
    request<import("./types").JobDecision>(`/api/queue`, {
      method: "POST",
      body: JSON.stringify({ job_id: jobId, resume_path, resume_filename, manual_fit, reviewed, manual }),
    }),
  manualResult: (jobId: string, action: "pending" | "not_applied" | "applied", confirmed: boolean,
                 expected_status: string, expected_resume: string, expected_url: string) =>
    request<{ decision: import("./types").JobDecision; warning: string }>(`/api/queue/${jobId}/manual-result`, {
      method: "POST",
      body: JSON.stringify({ action, confirmed, expected_status, expected_resume, expected_url }),
    }),
  queueRemove: (jobId: string) =>
    request(`/api/queue/${jobId}`, { method: "DELETE" }),
  queue: () => request<{ items: import("./types").PrivateJob[]; count: number }>(`/api/queue`),

  preferences: () => request<import("./types").DiscoveryPreferences>("/api/discovery/preferences"),
  savePreferences: (settings: import("./types").DiscoverySettings, previous: import("./types").DiscoverySettings) =>
    request<import("./types").DiscoveryPreferences>("/api/discovery/preferences", {
      method: "POST", body: JSON.stringify({ settings, previous }),
    }),
  discovery: () => request<import("./types").DiscoveryResponse>("/api/discovery"),
  savePreview: (job_id: string, time: string, favorite: boolean) =>
    request<{ job_id: string; added: boolean }>("/api/discovery/save", {
      method: "POST", body: JSON.stringify({ job_id, time, favorite }),
    }),

  // 任务
  submitTask: (kind: string, params: Record<string, unknown>) =>
    request<{ task: import("./types").TaskInfo }>(`/api/tasks`, {
      method: "POST",
      body: JSON.stringify({ kind, params }),
    }),
  tasks: () => request<{ tasks: import("./types").TaskInfo[] }>(`/api/tasks`),
  task: (id: string) => request<{ task: import("./types").TaskInfo }>(`/api/tasks/${id}`),

  // 浏览器会话
  browserSessions: () =>
    request<{ sessions: import("./types").BrowserSessionInfo[] }>(`/api/browser/sessions`),
  browserTabs: () =>
    request<{ tabs: import("./types").BrowserTabInfo[] }>(`/api/browser/tabs`),
  browserFocus: (applicationId: string) =>
    request<{ ok: boolean }>(`/api/browser/focus`, {
      method: "POST",
      body: JSON.stringify({ application_id: applicationId }),
    }),

  // 私人看板
  dashboard: () => request<import("./types").DashboardPayload>(`/api/dashboard`),
  syncLocal: () => request<{ data: import("./types").DashboardPayload }>(`/api/sync`, { method: "POST" }),
  application: (id: string) => request<import("./types").Application>("/api/applications/" + id),
  updateApplication: (id: string, changes: object) =>
    request<{ application: import("./types").Application }>(`/api/applications/${id}`, {
      method: "PATCH",
      body: JSON.stringify(changes),
    }),
  resolveRequirement: (id: string, payload: Record<string, unknown>) =>
    request<{ requirement: import("./types").Requirement }>(`/api/requirements/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  duplicates: () =>
    request<{ items: Array<Record<string, unknown>> }>(`/api/private/duplicates`),
};
