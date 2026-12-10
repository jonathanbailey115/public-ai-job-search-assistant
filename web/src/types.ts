export type Status =
  | "new"
  | "prepared"
  | "applied" | "assessment"
  | "interviewing"
  | "offer"
  | "rejected"
  | "skipped";

export interface Verify {
  level: "real" | "check" | "fake";
  reasons: string[];
  good: string[];
  checked_at: string;
}

export interface Card {
  key: string;
  company: string;
  title: string;
  location: string;
  url: string;
  source: string;
  first_seen: string | null;
  score: number | null;
  reason: string | null;
  co_op: "likely" | "check" | "no" | null;
  model: string | null;
  role_family: string | null;
  job_type: string | null;
  location_class: string | null;
  work_mode: string | null;
  hybrid_option?: boolean;
  commute_minutes: number | null;
  needs_housing: boolean;
  housing_support: string | null;
  pay_min_hourly: number | null;
  pay_max_hourly: number | null;
  pay_note: string | null;
  verify?: Verify | null;
  status: Status;
  has_resume: boolean;
  has_cover_letter: boolean;
  applied_at: string | null;
  updated: string | null;
}

export interface HistoryItem {
  ts: string;
  status: string;
  note: string | null;
}

export interface Answer {
  question: string;
  answer: string;
  edited: boolean;
}

export interface Task {
  busy: string | null;
  busy_started?: number | null;
  last_run_finished?: string | null;
  label: string | null;
  running: boolean;
  started: number | null;
  exit_code: number | null;
  log: string;
}

export interface Keyword {
  term: string;
  kind: string;
  required: boolean;
  evidence?: string;
  profile_wording?: string;
  suggestion?: string;
}

export interface KeywordReport {
  method: "ai" | "heuristic";
  have: Keyword[];
  say_differently: Keyword[];
  missing: Keyword[];
  coverage: number | null;
  coverage_with_suggestions: number | null;
  title: { title: string; on_resume: boolean; where: string | null; note: string };
  numbers: { with_numbers: number; total: number };
}

export interface Job extends Card {
  description: string;
  kit_status: "ready" | "needs_review" | "blocked" | null;
  kit_todo: number;
  emails: { id: number; received_at: string | null; subject: string | null; label: string | null }[];
  strengths: string[];
  gaps: string[];
  co_op_reason: string | null;
  filter_reasons: string[];
  factcheck_notes: string[];
  keywords: KeywordReport | null;
  cover_letter_text: string | null;
  cover_letter_notes: string[];
  has_cover_letter_pdf: boolean;
  asks_cover_letter: boolean;
  answers: Answer[];
  user_notes: string;
  skip_reason: string | null;
  history: HistoryItem[];
  statuses: Status[];
  task: Task;
}

export interface SourceStats {
  boards: number;
  failed: number;
  postings: number;
}

export interface LookItem {
  company: string;
  title: string;
  url: string;
  location: string;
  score: number;
  reason: string;
  co_op: string;
  key: string;
  needs_housing: boolean;
}

export interface Today {
  last_run: null | {
    started: string;
    finished: string;
    ok: boolean;
    trigger: string | null;
    new: number | null;
    collected: number | null;
    kept: number | null;
    prepared: number | null;
    scored_by_ai: number | null;
    cost_usd: number | null;
    sources: Record<string, SourceStats>;
    failed_boards: string[];
    errors: string[];
    worth_a_look: LookItem[];
  };
  recent_runs: {
    started: string;
    finished: string | null;
    ok: number | null;
    trigger: string | null;
    state: "ok" | "failed" | "running" | "stopped";
    prepared: number | null;
    new: number | null;
  }[];
  ready: Card[];
  counts: Record<Status, number>;
  spend: { month: number; cap: number };
  key: { level: string; days_left: number | null; expires: string | null; has_key: boolean };
  task: Task;
}

export interface SettingItem {
  name: string;
  label: string;
  min: number;
  max: number;
  value: number | null;
  default: number | null;
  overridden: boolean;
}
