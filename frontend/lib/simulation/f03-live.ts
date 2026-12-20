import { getAccessToken } from "@/lib/supabase/client";

export type F03Mode = "training" | "test";
export type F03Phase =
  | "introduction"
  | "history_taking"
  | "examination"
  | "investigations"
  | "diagnosis_and_plan"
  | "completed";

export type F03Session = {
  session_id: string;
  mode?: F03Mode;
  case_code?: string;
  case_version_id?: string;
  version_number?: number;
  duration_minutes?: number | null;
  current_phase: F03Phase;
  is_paused: boolean;
  is_completed: boolean;
  diagnosis: string | null;
  treatment_plan: string | null;
  events: {
    event_id: string;
    event_type: string;
    phase: string;
    timestamp: string;
    details: Record<string, unknown>;
  }[];
  messages: {
    role: string;
    action: string;
    content: string;
  }[];
};

export type F05ClinicalOption = { id: string; label: string; category: string };
export type F05ClinicalOptions = {
  session_id: string;
  current_phase: F03Phase;
  examinations: F05ClinicalOption[];
  investigations: F05ClinicalOption[];
  imaging: F05ClinicalOption[];
};

export type F05ClinicalReview = {
  status: "review_only_not_graded";
  request_counts: {
    examination: number;
    investigation_or_imaging: number;
    repeated: number;
    unavailable: number;
    not_indicated: number;
    unrated: number;
  };
  essential_actions: { total: number; attempted: number; not_requested: number };
};

/** Learner-safe demographics from the owned, published session blueprint. */
export type F05PatientSummary = {
  display_name: string | null;
  age_months: number | null;
  sex: string | null;
  weight_kg: number | null;
  respondent_role: string | null;
  short_brief: string | null;
};

export class F03HttpError extends Error {
  constructor(
    public status: number,
    message: string
  ) {
    super(message);
  }
}


async function request<T>(
  path: string,
  method: "GET" | "POST" = "GET",
  body?: Record<string, unknown>,
  requestId?: string
): Promise<T> {
  const base = process.env.NEXT_PUBLIC_API_URL;

  if (!base) {
    throw new Error("NEXT_PUBLIC_API_URL is missing.");
  }

  const token = await getAccessToken();

  const response = await fetch(
    `${base.replace(/\/$/, "")}/api/v1/simulation${path}`,
    {
      method,
      cache: "no-store",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/json",
        ...(body ? { "Content-Type": "application/json" } : {}),
        ...(requestId ? { "Idempotency-Key": requestId } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    }
  );

  const data: unknown = await response.json().catch(() => null);

  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? (data as { detail: unknown }).detail
        : null;

    const validationMessage = Array.isArray(detail)
      ? detail
          .filter((entry): entry is { loc?: unknown; msg?: unknown } =>
            entry !== null && typeof entry === "object")
          .slice(0, 3)
          .map((entry) => {
            const location = Array.isArray(entry.loc)
              ? entry.loc.filter((part): part is string | number =>
                  typeof part === "string" || typeof part === "number").join(".")
              : "request";
            return `${location}: ${typeof entry.msg === "string" ? entry.msg : "Invalid value"}`;
          })
          .join("; ")
      : "";
    throw new F03HttpError(
      response.status,
      typeof detail === "string"
        ? detail
        : validationMessage || `Simulation API returned HTTP ${response.status}`
    );
  }

  return data as T;
}

export const f03Live = {
  patientSummary(sessionId: string) {
    return request<F05PatientSummary>(`/sessions/${sessionId}/patient-summary`);
  },
  baselineVitals(sessionId: string) {
    return request<Record<string, { value: string; unit: string }>>(`/sessions/${sessionId}/baseline-vitals`);
  },
  clinicalOptions(sessionId: string) {
    return request<F05ClinicalOptions>(`/sessions/${sessionId}/clinical-options`);
  },
  clinicalReview(sessionId: string) {
    return request<F05ClinicalReview>(`/sessions/${sessionId}/clinical-review`);
  },



  startPublished(caseCode: string, mode: F03Mode) {
    return request<F03Session>("/sessions/from-case", "POST", {
      case_code: caseCode,
      mode,
    });
  },



  get(sessionId: string) {
    return request<F03Session>(`/sessions/${sessionId}`);
  },

  action(
    sessionId: string,
    action:
      | "phase"
      | "pause"
      | "resume"
      | "diagnosis"
      | "complete"
      | "examinations"
      | "investigations",
    body: Record<string, unknown>,
    requestId: string
  ) {
    return request<Record<string, unknown>>(
      `/sessions/${sessionId}/${action}`,
      "POST",
      body,
      requestId
    );
  },
  /** `lang` follows the UI language: "ar" returns the report in Arabic. */
  /**
   * judge=false returns the rules-only report at once (ai_review_pending=true
   * when an AI judge layer will follow); ask again with judge=true for it.
   */
  evaluation(sessionId: string, refresh = false, lang: "en" | "ar" = "en", judge = true) {
    const params = new URLSearchParams({ lang });
    if (refresh) params.set("refresh", "true");
    if (!judge) params.set("judge", "false");
    return request<SimulationEvaluationReport>(
      `/sessions/${sessionId}/evaluation?${params.toString()}`
    );
  },
};

export type EvidenceReference = {
  chunk_id: string;
  source_id: string;
  source_type: "textbook" | "guideline";
  source_title: string;
  author: string | null;
  edition: string | null;
  chapter: string | null;
  chapter_confidence: string;
  section: string | null;
  page_start: number | null;
  page_end: number | null;
  page_label: string;
  supporting_passage: string;
};

export type EvaluatedAction = {
  action_id: string;
  simulation_id: string;
  case_id: string;
  sequence_index: number;
  action_name: string;
  action_category:
    | "history_taking"
    | "physical_examination"
    | "laboratory_tests"
    | "imaging"
    | "treatments_and_management"
    | "reassessment"
    | "final_diagnosis";
  timestamp: string;
  elapsed_seconds: number | null;
  priority_level: "critical" | "high" | "medium" | "low";
  expected_status: string;
  actual_status: string;
  clinical_context: string;
  related_findings: string | null;
  evaluation_status: "approved" | "not_approved" | "partially_approved" | "unnecessary" | "not_applicable";
  timing_appropriate: boolean;
  timing_note: string | null;
  explanation: string;
  clinical_importance: string;
  references: EvidenceReference[];
  /** Exact share of the credit (0..1) when graded finer than the status. */
  credit_share?: number | null;
  /** The case item it answers (e.g. "oxygen_saturation"). */
  item_id?: string | null;
};

export type MissedExpectedAction = {
  item_id: string;
  action_name: string;
  action_category: string;
  priority_level: "critical" | "high" | "medium" | "low";
  clinical_rationale: string;
  references: EvidenceReference[];
  /** The caregiver told it without being asked (half credit, details not explored). */
  volunteered?: boolean;
};

export type CategoryBreakdown = {
  category: string;
  label: string;
  performed_count: number;
  approved_count: number;
  partially_approved_count: number;
  not_approved_count: number;
  unnecessary_count: number;
  missed_essential_count: number;
  /** Essential blueprint items covered / required (same numbers as the summary). */
  essential_done?: number | null;
  essential_total?: number | null;
  score_percent: number;
};

export type EvaluationDomain =
  | "communication"
  | "history"
  | "examination"
  | "investigations"
  | "diagnosis"
  | "management";

export type DomainItem = {
  item_id: string;
  label: string;
  done: boolean;
  /** Done only in part (e.g. a plan covering some expected steps). */
  partial?: boolean;
  /** The student's own words (or log entry) that show the item; empty when missed. */
  evidence: string;
  method: "deterministic" | "judge";
};

export type DomainScore = {
  domain: EvaluationDomain;
  label: string;
  weight: number;
  score_percent: number;
  applicable: boolean;
  items: DomainItem[];
  categories?: string[];
  essential_done?: number | null;
  essential_total?: number | null;
};

export type CriticalError = { code: string; message: string; evidence: string };
export type ReviewFlag = { code: string; message: string };

export type SimulationEvaluationReport = {
  evaluation_id: string;
  simulation_id: string;
  case_id: string;
  evaluated_at: string;
  overall_score_percent: number;
  clinical_competency_band: string;
  summary_feedback: string;
  strengths: string[];
  areas_for_improvement: string[];
  diagnosis_evaluation: {
    submitted_diagnosis: string | null;
    expected_diagnosis: string | null;
    evaluation_status: "approved" | "not_approved" | "partially_approved" | "unnecessary" | "not_applicable";
    priority_level: "critical" | "high" | "medium" | "low";
    explanation: string;
    differentials_to_consider: string[];
    references: EvidenceReference[];
  };
  category_breakdown: CategoryBreakdown[];
  evaluated_actions: EvaluatedAction[];
  missed_critical_and_high_actions: MissedExpectedAction[];
  rag_sources_used: string[];
  evaluator_version?: string;
  /** Approved matrix: overall_score_percent is the weighted sum of these domains. */
  domain_scores?: DomainScore[];
  critical_errors?: CriticalError[];
  passed?: boolean | null;
  pass_mark_percent?: number | null;
  review_flags?: ReviewFlag[];
  scoring_method?: string;
  language?: "en" | "ar";
  ai_review_pending?: boolean;
  /** The AI reviewer gave no usable answer this time; ask again later. */
  ai_review_failed?: boolean;
  /** "hybrid" (keywords + meaning) or "keyword" (semantic search was unavailable). */
  knowledge_search?: "hybrid" | "keyword" | "";
};
