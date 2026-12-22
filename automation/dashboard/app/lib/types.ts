// 共享类型（R7/R10）：岗位（公开白名单）、私人叠加、申请记录、来源运行。
export interface JobSourceRef {
  provider: string;
  url: string;
  source_state?: string;
  last_seen_at?: string;
  last_detail_at?: string;
  last_fetch_status?: string;
}

export interface ApplicationRoute {
  kind: "login" | "form" | "resume" | "manual" | "unavailable";
  hint: string;
}

export interface PublicJob {
  application_route?: ApplicationRoute;
  job_id: string;
  company: string;
  title: string;
  location: string;
  work_mode: string;
  category: string;
  salary_raw: string;
  inferred_fields?: string[];
  days_per_week: number | null;
  months: number | null;
  degree?: string;
  posted_date: string;
  deadline_raw: string;
  deadline_date: string;
  first_seen_at: string;
  last_detail_at: string;
  jd_text: string;
  state: string;
  sources: JobSourceRef[];
}

export interface JobDecision {
  favorite: number;
  disliked: number;
  queue_status: string;
  queue_reason: string;
  resume_path: string;
  resume_filename: string;
  fit_hint: string;
}

export interface JobRanking {
  rank_score: number | null;
  rank_verdict: string;
  rank_status: string;
  location_verdict?: string;
  language_gate?: string;
}

export interface PrivateJob extends PublicJob {
  can_check_entry?: boolean;
  decision: JobDecision | null;
  ranking: JobRanking | null;
  submission_portals: string[];
}

export interface JobListResponse {
  total: number;
  page: number;
  per_page: number;
  items: PublicJob[];
  facets: Record<string, Array<{ value: string; count: number }>>;
}

export interface PrivateJobListResponse extends Omit<JobListResponse, "items"> {
  items: PrivateJob[];
}

export interface Application {
  id: string;
  portal: string;
  company: string;
  title: string;
  url: string;
  status: string;
  sector: string;
  role_type: string;
  location: string;
  work_mode: string;
  fit_rating: string;
  deadline: string;
  contact_person: string;
  next_action: string;
  next_action_date: string;
  notes: string;
  tags: string[];
  resume: string;
  receipt: string;
  error: string;
  steps: string[];
  job_id?: string;
  applied_at?: string;
  created_at: string;
  updated_at: string;
  events?: Array<{ from_status: string; to_status: string; note: string; created_at: string }>;
}

export interface Requirement {
  id: string;
  portal: string;
  field_key: string;
  label: string;
  data_type: string;
  required: boolean;
  sensitive: boolean;
  profile_path: string;
  resolution_status: string;
  occurrences: number;
  last_seen: string;
  last_issue: string;
  sample_context: Array<{ company?: string; title?: string; url?: string }>;
}

export interface SourceRun {
  id: string;
  portal: string;
  status: string;
  mode: string;
  keyword: string;
  location: string;
  discovered_count: number;
  new_count: number;
  entry_url: string;
  message: string;
  finished_at: string;
  details?: {
    batch_id?: string;
    list_requests?: number;
    detail_requests?: number;
    detail_cache_hits?: number;
    added?: number;
    updated?: number;
    unchanged?: number;
    suspected_duplicates?: number;
    failures?: number;
    truncated?: boolean;
    partial?: boolean;
    jobs?: Array<{ job_id?: string; title: string; company: string; url: string; is_new?: boolean; already_tracked?: boolean }>;
    errors?: string[];
  };
}

export interface JobSource {
  portal: string;
  name: string;
  category: string;
  tier: string;
  enabled: boolean;
  mode: string;
  entry_url: string;
  cadence: string;
  description: string;
  seen_count: number;
  health: string;
  message: string;
  last_run?: SourceRun | null;
}

export interface DashboardPayload {
  applications: Application[];
  requirements: Requirement[];
  sources: JobSource[];
  source_runs: SourceRun[];
  scrape_activity: Array<{ date: string; discovered_count: number; new_count: number; runs: number }>;
  source_summary: {
    primary: number; enabled: number; healthy: number; warnings: number;
    tracked_jobs: number; batches: number;
  };
  summary: {
    total: number; active: number; applied: number; interview: number; offer: number;
    missing_fields: number;
    status_counts: Record<string, number>;
    portal_counts: Record<string, number>;
    activity: Array<{ date: string; count: number }>;
  };
}

export interface BrowserSessionInfo {
  session_id: string;
  profile: string;
  port: number;
  pid: number;
  created_at: string;
  last_checked_at?: string;
  tabs: number;
  state: string;
}

export interface BrowserTabInfo {
  session_id: string;
  profile?: string;
  target_id: string;
  title: string;
  url: string;
}

export interface TaskInfo {
  id: string;
  kind: string;
  params: Record<string, unknown>;
  status: "queued" | "running" | "succeeded" | "partial" | "failed" | "interrupted" | "blocked";
  progress?: Array<{ ts: string; message: string }>;
  result?: Record<string, unknown>;
  error?: string;
  created_at: string;
  started_at?: string;
  finished_at?: string;
}

export interface DiscoverySettings {
  nationwide_remote: boolean;
  web_sources: string[];
  keywords: string[];
  cities: string[];
  sources: string[];
  companies: string[];
  limit: number;
  detail_limit: number;
  min_daily_salary: number | null;
  days_per_week: number | null;
  months: number | null;
  available_from: string | null;
  preferred_industries: string[];
  preferred_companies: string[];
  exclude_companies: string[];
  exclude_keywords: string[];
  daily_at: string | null;
}

export interface DiscoveryPreferences {
  web_choices?: Record<string, string>;
  settings: DiscoverySettings;
  companies: Record<string, string>;
  boards?: Record<string, { name: string; url: string; mode: string; group?: string; note?: string }>;
  custom: boolean;
}

export interface DiscoveryResponse {
  warning?: string;
  search_running?: boolean;
  saved?: string[];
  schedule?: { next: string; message: string };
  campus_index?: { time: string; count: number; links: { title: string; company: string; city: string; url: string }[] } | null;
  daily_at: string | null;
  report: {
    web?: {
      runs: { name: string; status: "ok" | "error" | "skipped"; received: number; matched: number; note: string }[];
      duplicates: number;
      links: { title: string; url: string; company: string; city: string; cached: boolean; checked_at: string }[];
    };
    time: string;
    keywords: string[];
    cities: string[];
    nationwide_remote?: boolean;
    remote_count?: number;
    daily?: {
      date: string; remote: number; due_soon: number; missing_jd: number;
      items: {
        job_id: string; title: string; company: string; location: string; url: string;
        current: boolean; has_jd: boolean; first_at: string;
        work_mode?: string; deadline?: string; salary?: string;
      }[];
    };
    runs: { name: string; status: string; received: number; notes: string[]; details: number; url?: string; candidates?: number; with_jd?: number }[];
    new: number;
    known: number;
    expired: number;
    filtered?: Record<string, number>;
    jobs: {
      job_id: string; company: string; title: string; url: string; location: string;
      provider: string; first: boolean; internship: boolean; jd: string; salary?: string;
      days_left?: number | null; jd_source?: "detail" | "list" | "cache" | "catalog" | "failed" | "missing";
      checked_on?: string; missing_fields?: string[];
      priority_company?: boolean; tracked?: boolean; work_mode?: string; remote_extra?: boolean;
      application_route?: ApplicationRoute;
      highlights?: string[]; checks?: string[]; industry?: string; match_reason?: string;
      deadline?: string; degree?: string; daysPerWeek?: number; months?: number;
    }[];
    boss: {
      checked_at: string; received: number; groups: number; details: number;
      links: { title: string; url: string; kind: string }[];
    } | null;
  } | null;
}
