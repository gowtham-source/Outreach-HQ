// Shared DB row shapes — kept loose so we don't have to bump this with
// every schema migration. Add fields here only when the dashboard reads
// them.

export type Tier = "S" | "A" | "B" | "C" | "Skip";

export type ApplyStatus =
  | "pending"
  | "queued"
  | "applied"
  | "rejected"
  | "interview"
  | "offer"
  | "ghosted"
  | "withdrawn";

export type ResumeStatus = "pending" | "generating" | "ready" | "failed" | "skipped";

export type OutreachStatus = "sent" | "replied" | "ghosted" | "rejected" | "interview" | "dry_run";

export interface Job {
  id: number;
  linkedin_job_id?: string | null;
  title: string;
  company_name: string | null;
  location: string | null;
  job_url: string | null;
  apply_url: string | null;
  description: string | null;
  seniority_level: string | null;
  employment_type: string | null;
  composite_score: number | null;
  priority_tier: Tier | null;

  // Service columns (migration 010)
  resume_status: ResumeStatus | null;
  resume_id: number | null;
  apply_path: "auto" | "manual" | "outreach_only" | null;
  apply_status: ApplyStatus | null;
  applied_at_manual: string | null;
  reply_status: string | null;
  reply_at: string | null;
  user_notes: string | null;
  pinned: boolean | null;
  hidden: boolean | null;
  service_processed_at: string | null;
  created_at?: string | null;
}

export interface OutreachEmail {
  id: number;
  company_name: string | null;
  recipient_name: string | null;
  recipient_email: string | null;
  recipient_linkedin_url: string | null;
  persona: string | null;
  subject: string | null;
  body: string | null;
  matched_project: string | null;
  personalization: string | null;
  outreach_status: OutreachStatus | null;
  reply_received: boolean | null;
  reply_received_at: string | null;
  reply_snippet: string | null;
  sent_at: string | null;
  created_at: string | null;
  dry_run?: boolean | null;
}

export interface LinkedInNote {
  id: number;
  recipient_name: string | null;
  recipient_role: string | null;
  recipient_linkedin_url: string | null;
  company_name: string | null;
  matched_project: string | null;
  about_company: string | null;
  note_body: string | null;
  note_status: "draft" | "sent" | "replied" | "ghosted" | null;
  created_at: string | null;
}

export interface TokenUsage {
  id: number;
  occurred_at: string;
  task: string;
  sub_task: string | null;
  model: string;
  provider: string;
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens: number | null;
  cost_usd: string | number;
  latency_ms: number | null;
  job_id: number | null;
}

export interface DashboardStats {
  jobs_total: number;
  jobs_high_priority: number;
  resumes_ready: number;
  resumes_failed: number;
  applications_sent: number;
  applications_pending: number;
  outreach_emails_total: number;
  outreach_replies: number;
  linkedin_notes_total: number;
  total_cost_usd: string | number;
  total_tokens: number;
}
