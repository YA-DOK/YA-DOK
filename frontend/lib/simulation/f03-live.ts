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
export type StructuredPatientAge = {
  value: number;
  unit: "hours" | "days" | "weeks" | "months" | "years";
  precision: "as_recorded" | "exact" | "approximate" | "unknown";
};

export type F05PatientSummary = {
  age?: StructuredPatientAge | null;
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
};
