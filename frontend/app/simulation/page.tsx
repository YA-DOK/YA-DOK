"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import AIEvaluatorReport from "@/components/simulation/AIEvaluatorReport";
import { createClient } from "@/lib/supabase/client";

type Phase =
  | "introduction"
  | "history_taking"
  | "examination"
  | "investigations"
  | "diagnosis_and_plan"
  | "completed";

type ChatMessage = {
  role: "patient" | "doctor" | "system";
  content: string;
};

type SimulationSession = {
  session_id: string;
  current_phase: Phase;
  is_completed?: boolean;
  is_paused?: boolean;
};

// F04_FRONTEND_INTEGRATION_V1: approved F02 -> F03 pinned session -> F04 messages.
type PublishedCase = {
  case_id: string;
  version_number: number;
  title: string;
  specialty: string;
  difficulty?: string;
};

type PublishedCasesResponse = {
  items: PublishedCase[];
  has_more: boolean;
};

type StoredMessage = {
  role: "student" | "patient";
  content: string;
};

type PatientChatResponse = {
  reply: string;
};

const sessionStorageKey = (userId: string) => `ya-dok:f04:session:${userId}`;
const toChatMessages = (saved: StoredMessage[]): ChatMessage[] =>
  saved.map((message) => ({
    role: message.role === "student" ? "doctor" : "patient",
    content: message.content,
  }));

const PHASES: { id: Phase; label: string }[] = [
  { id: "introduction", label: "Introduction" },
  { id: "history_taking", label: "Medical History" },
  { id: "examination", label: "Physical Examination" },
  { id: "investigations", label: "Investigations" },
  { id: "diagnosis_and_plan", label: "Diagnosis & Treatment" },
  { id: "completed", label: "Completed" },
];

const PHASE_DESCRIPTIONS: Record<Phase, string> = {
  introduction:
    "Start by introducing yourself to the patient and understanding the reason for the visit.",
  history_taking:
    "Gather details about the symptoms and medical history.",
  examination: "Request the appropriate physical examinations.",
  investigations:
    "Request the necessary laboratory tests and investigations.",
  diagnosis_and_plan:
    "Enter your suspected diagnosis and treatment plan.",
  completed: "The simulation has ended.",
};

function getErrorMessage(data: unknown): string {
  if (typeof data === "string") return data;

  if (data && typeof data === "object") {
    const value = data as Record<string, unknown>;

    if (typeof value.detail === "string") return value.detail;
    if (value.detail && typeof value.detail === "object") {
      const detail = value.detail as Record<string, unknown>;
      if (typeof detail.message === "string") {
        return typeof detail.code === "string"
          ? `${detail.code}: ${detail.message}`
          : detail.message;
      }
    }
    if (typeof value.message === "string") return value.message;
    if (typeof value.error === "string") return value.error;
  }

  return "An unexpected error occurred. Please try again.";
}

function getResponseText(data: unknown): string {
  if (typeof data === "string") return data;

  if (data && typeof data === "object") {
    const value = data as Record<string, unknown>;

    for (const key of [
      "answer",
      "response",
      "message",
      "result",
      "content",
      "reply",
    ]) {
      if (typeof value[key] === "string") {
        return value[key] as string;
      }
    }

    return JSON.stringify(data, null, 2);
  }

  return "The request was completed, but no additional response details were returned.";
}

export default function SimulationPage() {
  // The report follows the language chosen in the simulation UI (saved by the
  // simulation workspace under this key); English until one is chosen.
  const [reportLanguage, setReportLanguage] = useState<"en" | "ar">("en");
  useEffect(() => {
    const read = () => {
      try {
        const saved = localStorage.getItem("yadok:simulation:lang");
        if (saved === "ar" || saved === "en") setReportLanguage(saved);
      } catch { /* storage may be disabled */ }
    };
    read();
    window.addEventListener("storage", read);
    return () => window.removeEventListener("storage", read);
  }, []);
  const [publishedCases, setPublishedCases] = useState<PublishedCase[]>([]);
  const [selectedCaseCode, setSelectedCaseCode] = useState("");
  const [restoring, setRestoring] = useState(true);
  const [authUserId, setAuthUserId] = useState<string | null>(null);

  const [session, setSession] = useState<SimulationSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [examination, setExamination] = useState("");
  const [investigation, setInvestigation] = useState("");
  const [diagnosis, setDiagnosis] = useState("");
  const [treatmentPlan, setTreatmentPlan] = useState("");
  const [resultLog, setResultLog] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  // Prevents concurrent requests when buttons are clicked rapidly.
  const actionLock = useRef(false);

  const apiBase = (
    process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000"
  ).replace(/\/+$/, "");

  const apiRequest = useCallback(
    async (
      path: string,
      method = "GET",
      body?: unknown,
      extraHeaders?: Record<string, string>,
    ) => {
      const supabase = createClient();

      const {
        data: { session: authSession },
        error: authError,
      } = await supabase.auth.getSession();

      if (authError || !authSession?.access_token) {
        throw new Error(
          "You need to sign in first. Return to the login page and try again.",
        );
      }

      const response = await fetch(
        `${apiBase}/api/v1${path.startsWith("/cases") ? "" : "/simulation"}${path}`,
        {
          method,
          headers: {
            Authorization: `Bearer ${authSession.access_token}`,
            "Content-Type": "application/json",
            ...extraHeaders,
          },
          ...(body !== undefined
            ? { body: JSON.stringify(body) }
            : {}),
        },
      );

      const text = await response.text();
      let data: unknown = null;

      if (text) {
        try {
          data = JSON.parse(text);
        } catch {
          data = text;
        }
      }

      if (!response.ok) {
        throw new Error(
          `HTTP ${response.status}: ${getErrorMessage(data)}`,
        );
      }

      return data;
    },
    [apiBase],
  );

  // Startup: use the same backend access control for restored sessions.
  // Store only the session ID locally; never persist medical messages in the browser.
  useEffect(() => {
    let active = true;

    async function initialize() {
      try {
        const supabase = createClient();
        const { data, error: authError } = await supabase.auth.getSession();
        const userId = data.session?.user.id;
        if (authError || !userId) {
          throw new Error("Sign in to load published cases and sessions.");
        }
        if (!active) return;
        setAuthUserId(userId);

        const allCases: PublishedCase[] = [];
        let offset = 0;
        // Fetch only public listing metadata, never private blueprints.
        for (let page = 0; page < 20; page += 1) {
          const list = (await apiRequest(
            `/cases?limit=50&offset=${offset}`,
          )) as PublishedCasesResponse;
          if (!Array.isArray(list.items)) {
            throw new Error("Case listing response is invalid.");
          }
          allCases.push(...list.items);
          if (!list.has_more || list.items.length === 0) break;
          offset += list.items.length;
        }
        if (!active) return;
        setPublishedCases(allCases);
        setSelectedCaseCode((current) => current || allCases[0]?.case_id || "");

        const rememberedId = window.localStorage.getItem(sessionStorageKey(userId));
        if (rememberedId) {
          try {
            const restored = (await apiRequest(
              `/sessions/${encodeURIComponent(rememberedId)}`,
            )) as SimulationSession;
            if (!restored?.session_id) throw new Error("Invalid restored session.");
            const history = (await apiRequest(
              `/sessions/${encodeURIComponent(rememberedId)}/messages?limit=100`,
            )) as StoredMessage[];
            if (!Array.isArray(history)) {
              throw new Error("Saved chat response is invalid.");
            }
            if (!active) return;
            setSession(restored);
            setMessages(toChatMessages(history));
          } catch (err) {
            // Clear stale/forbidden sessions only; don't hide temporary network errors.
            if (err instanceof Error && /^HTTP 404:/.test(err.message)) {
              window.localStorage.removeItem(sessionStorageKey(userId));
            } else {
              throw err;
            }
          }
        }
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Unable to load simulation.");
      } finally {
        if (active) setRestoring(false);
      }
    }

    void initialize();
    return () => { active = false; };
  }, [apiRequest]);

  function returnToCaseSelection() {
    if (authUserId) window.localStorage.removeItem(sessionStorageKey(authUserId));
    setSession(null);
    setMessages([]);
    setResultLog([]);
    setError("");
  }

  async function runAction(action: () => Promise<void>) {
    if (actionLock.current) return;

    actionLock.current = true;
    setLoading(true);
    setError("");

    try {
      await action();
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "An error occurred while performing the operation.",
      );
    } finally {
      actionLock.current = false;
      setLoading(false);
    }
  }

  function requirePhase(expected: Phase, message: string): boolean {
    if (!session) {
      setError("Start a simulation session first.");
      return false;
    }

    if (session.is_completed || session.current_phase === "completed") {
      setError("The session has already ended.");
      return false;
    }

    if (session.is_paused) {
      setError("The session is paused.");
      return false;
    }

    if (session.current_phase !== expected) {
      setError(message);
      return false;
    }

    return true;
  }

  async function startSimulation() {
    if (!selectedCaseCode) {
      setError("Select an approved published case first.");
      return;
    }

    await runAction(async () => {
      const created = (await apiRequest("/sessions/from-case", "POST", {
        case_code: selectedCaseCode,
        mode: "training",
      })) as SimulationSession;
      if (!created?.session_id) {
        throw new Error("The backend did not return a session ID.");
      }

      setSession(created);
      if (authUserId) {
        window.localStorage.setItem(sessionStorageKey(authUserId), created.session_id);
      }
      setMessages([]);
      setResultLog([]);
      setDiagnosis("");
      setTreatmentPlan("");
      setQuestion("");
      setExamination("");
      setInvestigation("");
    });
  }

  async function sendQuestion() {
    if (!question.trim()) return;
    if (!requirePhase(
      "history_taking",
      "Patient questions are available in the Medical History phase only.",
    )) return;

    const submittedQuestion = question.trim();
    await runAction(async () => {
      const data = (await apiRequest(
        `/sessions/${session!.session_id}/messages`,
        "POST",
        {
          client_message_id: crypto.randomUUID(),
          content: submittedQuestion,
        },
      )) as PatientChatResponse;
      if (typeof data?.reply !== "string" || !data.reply.trim()) {
        throw new Error("The AI patient returned an invalid response.");
      }
      setMessages((current) => [
        ...current,
        { role: "doctor", content: submittedQuestion },
        { role: "patient", content: data.reply },
      ]);
      setQuestion("");
    });
  }

  async function requestExamination() {
    if (!examination.trim()) return;

    if (
      !requirePhase(
        "examination",
        "Physical examination requests are only available during the physical examination phase.",
      )
    ) {
      return;
    }

    const name = examination.trim();

    await runAction(async () => {
      const data = await apiRequest(
        `/sessions/${session!.session_id}/examinations`,
        "POST",
        { examination_name: name },
        { "Idempotency-Key": crypto.randomUUID() },
      );

      setResultLog((current) => [
        `Physical examination: ${name}\n${getResponseText(data)}`,
        ...current,
      ]);

      setExamination("");
    });
  }

  async function requestInvestigation() {
    if (!investigation.trim()) return;

    if (
      !requirePhase(
        "investigations",
        "Investigation requests are only available during the investigations phase.",
      )
    ) {
      return;
    }

    const name = investigation.trim();

    await runAction(async () => {
      const data = await apiRequest(
        `/sessions/${session!.session_id}/investigations`,
        "POST",
        { investigation_name: name },
        { "Idempotency-Key": crypto.randomUUID() },
      );

      setResultLog((current) => [
        `Test or investigation: ${name}\n${getResponseText(data)}`,
        ...current,
      ]);

      setInvestigation("");
    });
  }

  async function advancePhase() {
    if (!session) return;

    if (session.is_completed || session.current_phase === "completed") {
      setError("The session has already ended.");
      return;
    }

    const currentIndex = PHASES.findIndex(
      (phase) => phase.id === session.current_phase,
    );

    if (currentIndex < 0) {
      setError("The current phase is unknown. Start a new session.");
      return;
    }

    const nextPhase = PHASES[currentIndex + 1];

    if (!nextPhase || nextPhase.id === "completed") {
      setError("Cannot move to another phase. Complete the diagnosis first.");
      return;
    }

    await runAction(async () => {
      const data = (await apiRequest(
        `/sessions/${session.session_id}/phase`,
        "POST",
        { phase: nextPhase.id },
        { "Idempotency-Key": crypto.randomUUID() },
      )) as Partial<SimulationSession>;

      // Use the phase returned by the backend when available.
      const confirmedPhase = data?.current_phase;

      if (
        confirmedPhase &&
        !PHASES.some((phase) => phase.id === confirmedPhase)
      ) {
        throw new Error("The backend returned an unrecognized phase name.");
      }

      const phaseToUse = confirmedPhase ?? nextPhase.id;

      setSession((current) =>
        current
          ? {
              ...current,
              current_phase: phaseToUse,
            }
          : current,
      );

      const confirmedLabel =
        PHASES.find((phase) => phase.id === phaseToUse)?.label ??
        phaseToUse;

      setMessages((current) => [
        ...current,
        {
          role: "system",
          content: `Current phase: ${confirmedLabel}`,
        },
      ]);
    });
  }

  async function submitDiagnosis() {
    if (
      !requirePhase(
        "diagnosis_and_plan",
        "Submit the diagnosis and treatment plan only during the diagnosis and treatment phase.",
      )
    ) {
      return;
    }

    if (!diagnosis.trim() || !treatmentPlan.trim()) {
      setError("Enter the diagnosis and treatment plan first.");
      return;
    }

    await runAction(async () => {
      const data = await apiRequest(
        `/sessions/${session!.session_id}/diagnosis`,
        "POST",
        {
          diagnosis: diagnosis.trim(),
          treatment_plan: treatmentPlan.trim(),
        },
        { "Idempotency-Key": crypto.randomUUID() },
      );

      setResultLog((current) => [
        `Diagnosis and treatment plan submitted.\n${getResponseText(data)}`,
        ...current,
      ]);
    });
  }

  async function completeSimulation() {
    if (!session) return;

    if (session.current_phase !== "diagnosis_and_plan") {
      setError(
        "Move to the diagnosis and treatment phase before ending the session.",
      );
      return;
    }

    await runAction(async () => {
      await apiRequest(
        `/sessions/${session.session_id}/complete`,
        "POST",
        undefined,
        { "Idempotency-Key": crypto.randomUUID() },
      );

      setSession((current) =>
        current
          ? {
              ...current,
              current_phase: "completed",
              is_completed: true,
            }
          : current,
      );

      setMessages((current) => [
        ...current,
        {
          role: "system",
          content:
            "The session has ended. Review the results log and the diagnosis you submitted.",
        },
      ]);
    });
  }

  const currentPhaseIndex = session
    ? PHASES.findIndex((phase) => phase.id === session.current_phase)
    : -1;

  const isCompleted =
    Boolean(session?.is_completed) ||
    session?.current_phase === "completed";

  const currentPhase = session?.current_phase;

  return (
    <main
      dir="ltr"
      className="min-h-screen bg-[#F5F7F3] px-4 py-6 text-[#20392D] sm:px-6 lg:px-8"
    >
      <div className="mx-auto max-w-7xl space-y-6">
        <header className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-sm font-medium text-[#6A8A76]">
              YA-DOK / Simulation Engine
            </p>

            <h1 className="mt-2 text-2xl font-bold sm:text-3xl">
              Clinical Simulation
            </h1>

            <p className="mt-2 text-sm leading-7 text-[#718174]">
              Practice clinical reasoning through an interactive session.
            </p>
          </div>

          {session && (
            <div className="rounded-xl border border-[#DFE8DC] bg-white px-4 py-3 text-sm">
              <span className="text-[#718174]">Session ID: </span>
              <span className="font-mono font-semibold">
                {session.session_id.slice(0, 8)}
              </span>
              <button
                type="button"
                disabled={loading || restoring}
                onClick={returnToCaseSelection}
                className="ml-4 text-xs font-semibold text-[#397253] underline disabled:opacity-50"
              >
                Change case
              </button>
            </div>
          )}
        </header>

        {error && (
          <div
            role="alert"
            className="flex items-start justify-between gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800"
          >
            <p className="leading-7">{error}</p>

            <button
              type="button"
              onClick={() => setError("")}
              className="font-bold"
              aria-label="Close error message"
            >
              ×
            </button>
          </div>
        )}

        {!session ? (
          <section className="rounded-2xl border border-[#DFE8DC] bg-white p-5 shadow-sm sm:p-8">
            <div className="max-w-3xl">
              <span className="rounded-full bg-[#ECF3EB] px-3 py-1.5 text-xs font-semibold text-[#397253]">
                Published Cases
              </span>
              <h2 className="mt-5 text-xl font-bold">Start with an approved case</h2>
              <p className="mt-2 text-sm leading-7 text-[#718174]">
                Choose an available published clinical case. The session uses its
                approved, pinned version; students cannot upload or modify case facts.
              </p>
            </div>
            <div className="mt-6 max-w-2xl">
              <label htmlFor="published-case" className="mb-2 block text-sm font-semibold">
                Medical Case
              </label>
              <select
                id="published-case"
                value={selectedCaseCode}
                onChange={(event) => setSelectedCaseCode(event.target.value)}
                disabled={loading || restoring || publishedCases.length === 0}
                className="w-full rounded-xl border border-[#DDE6DA] bg-white p-3 text-sm outline-none focus:border-[#6A9A75]"
              >
                {publishedCases.length === 0 && (
                  <option value="">{restoring ? "Loading cases..." : "No published cases available"}</option>
                )}
                {publishedCases.map((item) => (
                  <option key={`${item.case_id}-${item.version_number}`} value={item.case_id}>
                    {item.title} — {item.specialty} (v{item.version_number})
                  </option>
                ))}
              </select>
            </div>
            <button
              type="button"
              onClick={startSimulation}
              disabled={loading || restoring || !selectedCaseCode || !authUserId}
              className="mt-5 rounded-xl bg-[#153E32] px-6 py-3 text-sm font-bold text-white transition hover:bg-[#245440] disabled:cursor-not-allowed disabled:opacity-50"
            >
              {loading ? "Starting session..." : "Start Simulation"}
            </button>
            <p className="mt-4 text-xs leading-6 text-[#87958A]">
              Training simulation only. Case publication is controlled by the clinical review workflow.
            </p>
          </section>
        ) : (
          <>
            {/* Phase progress */}
            <section className="rounded-2xl border border-[#DFE8DC] bg-white p-5 shadow-sm sm:p-6">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <h2 className="font-bold">Session Phases</h2>

                <span className="text-sm text-[#718174]">
                  {isCompleted ? "Session Completed" : "Current Phase"}
                </span>
              </div>

              <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                {PHASES.map((phase, index) => {
                  const active = index === currentPhaseIndex;
                  const finished = index < currentPhaseIndex;

                  return (
                    <div
                      key={phase.id}
                      className={`rounded-xl border p-3 ${
                        active
                          ? "border-[#397253] bg-[#ECF3EB]"
                          : finished
                            ? "border-[#D7E5D3] bg-[#F7FAF5]"
                            : "border-[#E7ECE5] bg-white"
                      }`}
                    >
                      <div
                        className={`flex h-8 w-8 items-center justify-center rounded-lg text-xs font-bold ${
                          active || finished
                            ? "bg-[#397253] text-white"
                            : "bg-[#F0F2ED] text-[#718174]"
                        }`}
                      >
                        {finished
                          ? "✓"
                          : String(index + 1).padStart(2, "0")}
                      </div>

                      <p className="mt-3 text-sm font-semibold">
                        {phase.label}
                      </p>
                    </div>
                  );
                })}
              </div>

              {currentPhase && (
                <p className="mt-5 text-sm leading-7 text-[#718174]">
                  {PHASE_DESCRIPTIONS[currentPhase]}
                </p>
              )}

              {!isCompleted && (
                <button
                  type="button"
                  onClick={advancePhase}
                  disabled={
                    loading ||
                    currentPhaseIndex < 0 ||
                    currentPhaseIndex >= PHASES.length - 2
                  }
                  className="mt-4 rounded-xl border border-[#D6E2D2] px-4 py-2.5 text-sm font-semibold text-[#356B47] hover:bg-[#F4F8F2] disabled:cursor-not-allowed disabled:opacity-50"
                >
                  Next Phase →
                </button>
              )}
            </section>

            <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.3fr)_minmax(320px,0.7fr)]">
              {/* Patient chat */}
              <section className="overflow-hidden rounded-2xl border border-[#DFE8DC] bg-white shadow-sm">
                <div className="border-b border-[#E7ECE5] p-5">
                  <h2 className="font-bold">Patient Chat</h2>

                  <p className="mt-1 text-sm text-[#718174]">
                    {currentPhase === "history_taking"
                      ? "Ask about symptoms and medical history."
                      : "Patient chat is only available during the medical history phase."}
                  </p>
                </div>

                <div
                  aria-live="polite"
                  className="flex min-h-[320px] max-h-[480px] flex-col gap-3 overflow-y-auto bg-[#FAFCF9] p-4"
                >
                  {messages.map((message, index) => (
                    <div
                      key={`${index}-${message.role}`}
                      className={`max-w-[90%] whitespace-pre-wrap rounded-2xl p-3 text-sm leading-7 ${
                        message.role === "doctor"
                          ? "self-start rounded-br-sm bg-[#153E32] text-white"
                          : message.role === "patient"
                            ? "self-end rounded-bl-sm border border-[#DFE8DC] bg-white text-[#20392D]"
                            : "self-center bg-[#ECF3EB] text-[#397253]"
                      }`}
                    >
                      <p className="mb-1 text-xs font-bold opacity-75">
                        {message.role === "doctor"
                          ? "You - Doctor"
                          : message.role === "patient"
                            ? "Patient"
                            : "System"}
                      </p>

                      {message.content}
                    </div>
                  ))}
                </div>

                {!isCompleted && (
                  <form
                    className="flex gap-2 border-t border-[#E7ECE5] p-4"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void sendQuestion();
                    }}
                  >
                    <input
                      value={question}
                      onChange={(event) => setQuestion(event.target.value)}
                      placeholder="Example: When did the pain start?"
                      maxLength={1000}
                      disabled={
                        loading || currentPhase !== "history_taking"
                      }
                      className="min-w-0 flex-1 rounded-xl border border-[#DDE6DA] px-4 py-3 text-sm outline-none focus:border-[#6A9A75] disabled:bg-gray-100"
                    />

                    <button
                      type="submit"
                      disabled={
                        loading ||
                        !question.trim() ||
                        currentPhase !== "history_taking" ||
                        isCompleted
                      }
                      className="rounded-xl bg-[#153E32] px-4 py-3 text-sm font-bold text-white disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      Send
                    </button>
                  </form>
                )}
              </section>

              {/* Clinical actions */}
              <div className="space-y-5">
                <section className="rounded-2xl border border-[#DFE8DC] bg-white p-5 shadow-sm">
                  <h2 className="font-bold">Physical Examination</h2>

                  <p className="mt-2 text-sm leading-7 text-[#718174]">
                    {currentPhase === "examination"
                      ? "Enter the physical examination you want to request."
                      : "Available when you reach the physical examination phase."}
                  </p>

                  <form
                    className="mt-4 space-y-3"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void requestExamination();
                    }}
                  >
                    <input
                      value={examination}
                      onChange={(event) => setExamination(event.target.value)}
                      placeholder="Example: Abdominal examination"
                      maxLength={200}
                      disabled={
                        loading || currentPhase !== "examination"
                      }
                      className="w-full rounded-xl border border-[#DDE6DA] px-3 py-3 text-sm outline-none focus:border-[#6A9A75] disabled:bg-gray-100"
                    />

                    <button
                      type="submit"
                      disabled={
                        loading ||
                        isCompleted ||
                        currentPhase !== "examination" ||
                        !examination.trim()
                      }
                      className="w-full rounded-xl border border-[#D6E2D2] px-4 py-3 text-sm font-semibold text-[#356B47] hover:bg-[#F4F8F2] disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      Request Examination
                    </button>
                  </form>
                </section>

                <section className="rounded-2xl border border-[#DFE8DC] bg-white p-5 shadow-sm">
                  <h2 className="font-bold">Tests & Investigations</h2>

                  <p className="mt-2 text-sm leading-7 text-[#718174]">
                    {currentPhase === "investigations"
                      ? "Request a laboratory test or diagnostic investigation."
                      : "Available when you reach the investigations phase."}
                  </p>

                  <form
                    className="mt-4 space-y-3"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void requestInvestigation();
                    }}
                  >
                    <input
                      value={investigation}
                      onChange={(event) =>
                        setInvestigation(event.target.value)
                      }
                      placeholder="Example: Complete blood count (CBC)"
                      maxLength={200}
                      disabled={
                        loading || currentPhase !== "investigations"
                      }
                      className="w-full rounded-xl border border-[#DDE6DA] px-3 py-3 text-sm outline-none focus:border-[#6A9A75] disabled:bg-gray-100"
                    />

                    <button
                      type="submit"
                      disabled={
                        loading ||
                        isCompleted ||
                        currentPhase !== "investigations" ||
                        !investigation.trim()
                      }
                      className="w-full rounded-xl border border-[#D6E2D2] px-4 py-3 text-sm font-semibold text-[#356B47] hover:bg-[#F4F8F2] disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      Request Test
                    </button>
                  </form>
                </section>

                <section className="rounded-2xl border border-[#DFE8DC] bg-white p-5 shadow-sm">
                  <h2 className="font-bold">Diagnosis & Treatment Plan</h2>

                  <p className="mt-2 text-sm leading-7 text-[#718174]">
                    {currentPhase === "diagnosis_and_plan"
                      ? "Record your clinical conclusion and proposed plan."
                      : "Diagnosis entry is available during the diagnosis and treatment phase."}
                  </p>

                  <div className="mt-4 space-y-3">
                    <label
                      htmlFor="diagnosis"
                      className="block text-sm font-medium"
                    >
                      Suspected Diagnosis
                    </label>

                    <textarea
                      id="diagnosis"
                      value={diagnosis}
                      onChange={(event) => setDiagnosis(event.target.value)}
                      rows={3}
                      placeholder="Enter the diagnosis and your reasoning..."
                      disabled={
                        loading || currentPhase !== "diagnosis_and_plan"
                      }
                      className="w-full rounded-xl border border-[#DDE6DA] p-3 text-sm leading-6 outline-none focus:border-[#6A9A75] disabled:bg-gray-100"
                    />

                    <label
                      htmlFor="treatment-plan"
                      className="block text-sm font-medium"
                    >
                      Treatment Plan
                    </label>

                    <textarea
                      id="treatment-plan"
                      value={treatmentPlan}
                      onChange={(event) =>
                        setTreatmentPlan(event.target.value)
                      }
                      rows={4}
                      placeholder="Enter the treatment and required follow-up plan..."
                      disabled={
                        loading || currentPhase !== "diagnosis_and_plan"
                      }
                      className="w-full rounded-xl border border-[#DDE6DA] p-3 text-sm leading-6 outline-none focus:border-[#6A9A75] disabled:bg-gray-100"
                    />

                    <button
                      type="button"
                      onClick={submitDiagnosis}
                      disabled={
                        loading ||
                        isCompleted ||
                        currentPhase !== "diagnosis_and_plan"
                      }
                      className="w-full rounded-xl bg-[#397253] px-4 py-3 text-sm font-bold text-white hover:bg-[#2D6145] disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      Submit Diagnosis & Plan
                    </button>
                  </div>
                </section>

                <section className="rounded-2xl border border-[#DFE8DC] bg-white p-5 shadow-sm">
                  <h2 className="font-bold">Results Log</h2>

                  {resultLog.length === 0 ? (
                    <p className="mt-3 text-sm leading-7 text-[#87958A]">
                      Examination results and responses will appear here after
                      requests are processed.
                    </p>
                  ) : (
                    <div className="mt-4 space-y-3">
                      {resultLog.map((result, index) => (
                        <pre
                          key={`${index}-${result.slice(0, 15)}`}
                          className="whitespace-pre-wrap break-words rounded-xl bg-[#F6F8F4] p-3 text-xs leading-6 text-[#405747]"
                        >
                          {result}
                        </pre>
                      ))}
                    </div>
                  )}
                </section>

                {!isCompleted && (
                  <button
                    type="button"
                    onClick={completeSimulation}
                    disabled={loading}
                    className="w-full rounded-xl bg-[#153E32] px-5 py-4 text-sm font-bold text-white transition hover:bg-[#245440] disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {loading ? "Processing..." : "End Simulation"}
                  </button>
                )}

                {isCompleted && (
                  <div className="rounded-xl border border-[#CFE1CB] bg-[#ECF3EB] p-4 text-sm font-semibold leading-7 text-[#356B47]">
                    The session has ended successfully. Review your evidence-based clinical evaluation below.
                  </div>
                )}
              </div>
            </div>

            {isCompleted && session && (
              <AIEvaluatorReport sessionId={session.session_id} language={reportLanguage} />
            )}
          </>
        )}
      </div>
    </main>
  );
}