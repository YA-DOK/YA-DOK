"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Clock,
  FileText,
  MinusCircle,
  XCircle,
} from "lucide-react";
import {
  f03Live,
  type EvaluatedAction,
  type EvidenceReference,
  type SimulationEvaluationReport,
} from "@/lib/simulation/f03-live";

type Props = {
  sessionId: string;
  language?: "en" | "ar";
};

const STATUS_META: Record<
  EvaluatedAction["evaluation_status"],
  { label: string; labelAr: string; bg: string; border: string; text: string }
> = {
  approved: {
    label: "Approved",
    labelAr: "مقبول إكلينيكيًا",
    bg: "rgba(42, 133, 98, 0.28)",
    border: "rgba(118, 226, 185, 0.55)",
    text: "#9ef5d2",
  },
  partially_approved: {
    label: "Partially Approved",
    labelAr: "مقبول جزئيًا / توقيت",
    bg: "rgba(168, 122, 34, 0.28)",
    border: "rgba(245, 200, 115, 0.55)",
    text: "#ffe3a3",
  },
  not_approved: {
    label: "Not Approved",
    labelAr: "غير مقبول",
    bg: "rgba(162, 52, 48, 0.30)",
    border: "rgba(255, 138, 128, 0.55)",
    text: "#ffc9c4",
  },
  unnecessary: {
    label: "Unnecessary",
    labelAr: "غير ضروري",
    bg: "rgba(120, 108, 92, 0.30)",
    border: "rgba(210, 195, 175, 0.45)",
    text: "#e5d8c5",
  },
  not_applicable: {
    label: "Not Applicable",
    labelAr: "غير منطبق",
    bg: "rgba(90, 110, 104, 0.24)",
    border: "rgba(160, 185, 176, 0.38)",
    text: "#cde0d4",
  },
};

const PRIORITY_META: Record<
  EvaluatedAction["priority_level"],
  { label: string; labelAr: string; bg: string; color: string }
> = {
  critical: { label: "CRITICAL", labelAr: "حرجة", bg: "rgba(190, 48, 44, 0.45)", color: "#ffd4cf" },
  high: { label: "HIGH", labelAr: "عالية", bg: "rgba(184, 115, 32, 0.40)", color: "#ffe4b5" },
  medium: { label: "MEDIUM", labelAr: "متوسطة", bg: "rgba(44, 118, 104, 0.40)", color: "#bdf2df" },
  low: { label: "LOW", labelAr: "منخفضة", bg: "rgba(80, 98, 92, 0.38)", color: "#d5e4dc" },
};

function StatusIcon({ status }: { status: EvaluatedAction["evaluation_status"] }) {
  if (status === "approved") return <CheckCircle2 size={15} color="#76e2b9" />;
  if (status === "partially_approved") return <AlertTriangle size={15} color="#ffd27d" />;
  if (status === "not_approved") return <XCircle size={15} color="#ff8e86" />;
  return <MinusCircle size={15} color="#d6cab8" />;
}

function ReferenceCard({ reference, ar = false }: { reference: EvidenceReference; ar?: boolean }) {
  const t = (en: string, arText: string) => (ar ? arText : en);
  const isGuideline = reference.source_type === "guideline";
  return (
    <div
      style={{
        marginTop: 8,
        padding: "9px 11px",
        borderRadius: 10,
        background: "rgba(10, 28, 24, 0.62)",
        border: "1px solid rgba(140, 191, 169, 0.26)",
        fontSize: 11.5,
      }}
    >
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center", marginBottom: 4 }}>
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 4,
            padding: "2px 7px",
            borderRadius: 999,
            fontSize: 10,
            fontWeight: 700,
            background: isGuideline ? "rgba(56, 128, 168, 0.35)" : "rgba(64, 138, 106, 0.35)",
            color: isGuideline ? "#bee6ff" : "#b8f5dc",
          }}
        >
          {isGuideline ? <FileText size={11} /> : <BookOpen size={11} />}
          {isGuideline ? t("Clinical Guideline", "دليل إكلينيكي") : t("Pediatric Textbook", "كتاب أطفال")}
        </span>
        <strong style={{ color: "#f2f7f2" }}>{reference.source_title}</strong>
        {reference.edition && <span style={{ color: "#b7cec2" }}>({reference.edition})</span>}
      </div>
      <div style={{ color: "#cde0d4", fontSize: 11, marginBottom: 5 }}>
        <span>
          <strong>{t("Chapter / Section:", "الفصل / القسم:")}</strong>{" "}
          {reference.chapter
            ? `${reference.chapter}${reference.section ? ` — ${reference.section}` : ""}`
            : reference.section || "Section unavailable"}
        </span>
        {" · "}
        <span>
          <strong>{t("Page:", "الصفحة:")}</strong> <span dir="ltr">{reference.page_label || "page unavailable"}</span>
        </span>
      </div>
      <blockquote
        dir="ltr"
        style={{
          margin: 0,
          paddingLeft: 9,
          borderLeft: "2px solid rgba(145, 234, 209, 0.45)",
          color: "#dcebe2",
          fontSize: 11,
          lineHeight: 1.5,
          whiteSpace: "pre-line",
        }}
      >
        {reference.supporting_passage}
      </blockquote>
    </div>
  );
}

/**
 * Post-simulation Body Interact-inspired AI Evaluator report.
 * Displays overall score, final diagnosis evaluation, category breakdown,
 * chronological action-by-action audit (priority, status, timing, explanation,
 * verified textbook/guideline citations), and missed essential actions.
 */
const AI_RETRIES = 2;
const AI_RETRY_DELAY_MS = 4000;

export default function AIEvaluatorReport({ sessionId, language = "en" }: Props) {
  // Everything loaded is tagged with the session+language it belongs to, so a
  // language switch shows the loading state without resetting state in the effect.
  const key = `${sessionId}:${language}`;
  const [loaded, setLoaded] = useState<{
    key: string;
    report: SimulationEvaluationReport | null;
    error: string;
    aiNote: string;
  }>({ key: "", report: null, error: "", aiNote: "" });
  const [activeFilter, setActiveFilter] = useState<string>("all");
  const current = loaded.key === key ? loaded : { key, report: null, error: "", aiNote: "" };
  const { report, error, aiNote } = current;

  useEffect(() => {
    let cancelled = false;
    // 1) The rules report comes back in about a second; show it at once.
    // 2) When an AI judge layer follows, ask again and swap it in.
    void (async () => {
      let quick: SimulationEvaluationReport | null = null;
      try {
        quick = await f03Live.evaluation(sessionId, false, language, false);
        if (cancelled) return;
        setLoaded({ key, report: quick, error: "", aiNote: "" });
        if (!quick.ai_review_pending) return;
        let full = await f03Live.evaluation(sessionId, false, language, true);
        // The AI reviewer sometimes gives no usable answer: try again a few
        // times before showing the rules-only grade as provisional.
        for (let attempt = 1; full.ai_review_failed && attempt <= AI_RETRIES && !cancelled; attempt += 1) {
          setLoaded({ key, report: quick, error: "", aiNote: "" });
          await new Promise((done) => setTimeout(done, AI_RETRY_DELAY_MS));
          if (cancelled) return;
          full = await f03Live.evaluation(sessionId, false, language, true);
        }
        if (cancelled) return;
        if (full.ai_review_failed) {
          setLoaded({
            key,
            report: { ...full, ai_review_pending: false },
            error: "",
            aiNote: language === "ar"
              ? "تقييم مبدئي بالقواعد فقط: المُقيِّم الذكي مش متاح دلوقتي. افتح التقرير تاني بعد شوية للتقييم الكامل."
              : "Provisional, rules-only grade: the AI reviewer is not available right now. Open the report again later for the full evaluation.",
          });
          return;
        }
        setLoaded({ key, report: full, error: "", aiNote: "" });
      } catch (reason: unknown) {
        if (cancelled) return;
        if (quick) {
          setLoaded({
            key,
            report: { ...quick, ai_review_pending: false },
            error: "",
            aiNote: language === "ar"
              ? "تعذّر الوصول للمُقيِّم الذكي؛ هذا هو التقييم بالقواعد فقط."
              : "The AI reviewer could not be reached; this is the rules-based evaluation.",
          });
        } else {
          setLoaded({
            key,
            report: null,
            error: reason instanceof Error ? reason.message : "AI Evaluation unavailable.",
            aiNote: "",
          });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [sessionId, language, key]);

  const tr = (en: string, ar: string) => (language === "ar" ? ar : en);

  if (error) {
    return (
      <section
        aria-label="AI Clinical Evaluation"
        style={{
          marginTop: 14,
          background: "rgba(18,49,42,0.88)",
          border: "1px solid #8cbfa94f",
          borderRadius: 14,
          padding: 14,
          color: "#ffd0ca",
          fontSize: 12,
        }}
      >
        <strong>{tr("AI Clinical Evaluation", "التقييم الإكلينيكي الذكي")}</strong>
        <p role="alert" style={{ margin: "6px 0 0" }}>{error}</p>
      </section>
    );
  }

  if (!report) {
    return (
      <section
        aria-label="AI Clinical Evaluation"
        style={{
          marginTop: 14,
          background: "rgba(18,49,42,0.88)",
          border: "1px solid #8cbfa94f",
          borderRadius: 14,
          padding: 16,
          color: "#f2f7f2",
          fontSize: 12,
        }}
      >
        <p role="status" style={{ margin: 0 }}>
          {tr(
            "Generating evidence-based clinical evaluation & textbook/guideline citations…",
            "جارٍ إعداد التقييم الإكلينيكي المفصّل والمراجع الطبية…"
          )}
        </p>
      </section>
    );
  }

  const diagMeta = STATUS_META[report.diagnosis_evaluation.evaluation_status];
  const isArabic = language === "ar";
  const domains = (report.domain_scores ?? []).filter((d) => d.applicable);
  // Quick rules-only report while the AI judge runs: its grade is provisional.
  const scorePending = Boolean(report.ai_review_pending);
  const criticalErrors = report.critical_errors ?? [];
  const reviewFlags = report.review_flags ?? [];
  const activeDomain = domains.find((d) => d.domain === activeFilter);
  const filteredActions =
    activeFilter === "all" || !activeDomain
      ? report.evaluated_actions
      : report.evaluated_actions.filter((a) => (activeDomain.categories ?? []).includes(a.action_category));

  return (
    <section
      aria-label="AI Clinical Evaluation Report"
      dir={isArabic ? "rtl" : "ltr"}
      lang={language}
      style={{
        marginTop: 16,
        textAlign: isArabic ? "right" : "left",
        background: "rgba(15, 40, 34, 0.92)",
        border: "1px solid rgba(140, 191, 169, 0.36)",
        borderRadius: 16,
        padding: 18,
        color: "#f2f7f2",
        fontSize: 12.5,
      }}
    >
      {/* Header & Overall Score */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 12,
          paddingBottom: 14,
          borderBottom: "1px solid rgba(140, 191, 169, 0.25)",
        }}
      >
        <div>
          <small style={{ color: "#91ead1", letterSpacing: 1.4, fontWeight: 700, fontSize: 10.5 }}>
            {tr("EVIDENCE-BASED PERFORMANCE DEBRIEF", "تقرير الأداء الإكلينيكي المبني على الأدلة")}
          </small>
          <h3 style={{ margin: "4px 0 3px", fontSize: 18 }}>
            {scorePending ? tr("Grading in progress…", "جارٍ حساب التقييم…") : report.clinical_competency_band}
          </h3>
          {/* The quick rules-only numbers change when the AI review lands, so no
              grade is shown until then (only what was done, below). */}
          {!scorePending && (
            <p style={{ margin: 0, fontSize: 12, color: "#cde0d4", maxWidth: 560 }}>
              {report.summary_feedback}
            </p>
          )}
        </div>
        <div
          style={{
            padding: "10px 18px",
            borderRadius: 14,
            background: "rgba(32, 92, 74, 0.45)",
            border: "1px solid rgba(145, 234, 209, 0.45)",
            textAlign: "center",
            minWidth: 112,
          }}
        >
          <div style={{ fontSize: 24, fontWeight: 800, color: "#9ef5d2" }}>
            {scorePending ? "…" : `${report.overall_score_percent.toFixed(0)}%`}
          </div>
          <small style={{ fontSize: 10.5, color: "#cde0d4" }}>
            {tr("Clinical Score", "الدرجة الإكلينيكية")}
          </small>
          {!scorePending && report.passed != null && (
            <div
              style={{
                marginTop: 6,
                padding: "2px 8px",
                borderRadius: 999,
                fontSize: 10.5,
                fontWeight: 800,
                background: report.passed ? "rgba(118,226,185,0.22)" : "rgba(255,120,110,0.22)",
                color: report.passed ? "#9ef5d2" : "#ffb4ac",
              }}
            >
              {report.passed ? tr("PASS", "ناجح") : tr("NOT PASSED", "غير ناجح")}
              {report.pass_mark_percent != null ? ` · ${tr("pass mark", "درجة النجاح")} ${report.pass_mark_percent.toFixed(0)}%` : ""}
            </div>
          )}
        </div>
      </div>

      {/* Critical safety errors: fail the attempt whatever the score */}
      {criticalErrors.length > 0 && (
        <div
          role="alert"
          style={{
            marginTop: 14,
            padding: 12,
            borderRadius: 12,
            background: "rgba(140, 30, 25, 0.35)",
            border: "1px solid rgba(255, 120, 110, 0.6)",
          }}
        >
          <strong style={{ color: "#ffb4ac", fontSize: 12.5 }}>
            {tr("Critical safety errors (the attempt fails)", "أخطاء حرجة تمس سلامة المريض (المحاولة غير ناجحة)")}
          </strong>
          <ul style={{ margin: "6px 0 0", paddingInlineStart: 18, fontSize: 11.5, color: "#ffe1dc" }}>
            {criticalErrors.map((c) => (
              <li key={c.code + c.message} style={{ marginBottom: 3 }}>
                {c.message}
                {c.evidence ? <em style={{ color: "#ffc9c2" }}> — “{c.evidence}”</em> : null}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Case content a clinician should check before the grade is trusted */}
      {reviewFlags.length > 0 && (
        <div
          style={{
            marginTop: 10,
            padding: 10,
            borderRadius: 12,
            background: "rgba(245, 200, 115, 0.1)",
            border: "1px dashed rgba(245, 200, 115, 0.55)",
            fontSize: 11.5,
            color: "#ffe9bd",
          }}
        >
          <strong>{tr("Needs doctor review", "يحتاج مراجعة طبيب")}: </strong>
          {reviewFlags.map((f) => f.message).join(" ")}
        </div>
      )}

      {(report.ai_review_pending || aiNote) && (
        <p
          role="status"
          style={{ margin: "10px 0 0", fontSize: 11.5, color: "#cde0d4", fontStyle: "italic" }}
        >
          {report.ai_review_pending
            ? tr(
                "The AI reviewer is checking your answers; the report updates in a few seconds…",
                "المُقيِّم الذكي يراجع إجاباتك؛ سيتحدّث التقرير خلال ثوانٍ…"
              )
            : aiNote}
        </p>
      )}

      {report.knowledge_search === "keyword" && !report.ai_review_pending && (
        <p role="note" style={{ margin: "6px 0 0", fontSize: 11, color: "#bfd4c8" }}>
          {tr(
            "References were matched by keywords only this time (the knowledge base search was unavailable); they improve automatically when it is back.",
            "المراجع اتطابقت بالكلمات فقط هذه المرة (البحث في قاعدة المعرفة لم يكن متاحًا)؛ وستتحسّن تلقائيًا عند عودته."
          )}
        </p>
      )}

      {/* Approved evaluation matrix: weighted domains with evidence per item */}
      {domains.length > 0 && (
        <div style={{ marginTop: 14 }}>
          <strong style={{ fontSize: 13 }}>
            {tr("Evaluation matrix", "مصفوفة التقييم")}
            {report.scoring_method === "rules+judge" ? (
              <small style={{ fontWeight: 400, color: "#bfd4c8" }}>
                {" "}· {tr("rules + AI judge (quotes verified)", "قواعد + مُقيِّم ذكي (الاقتباسات متحقق منها)")}
              </small>
            ) : null}
          </strong>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
              gap: 9,
              marginTop: 8,
            }}
          >
            {domains.map((d) => {
              const filterable = (d.categories ?? []).length > 0;
              const selected = activeFilter === d.domain;
              const hasEssentials = d.essential_total != null && d.essential_done != null;
              return (
                <div
                  key={d.domain}
                  style={{
                    padding: "9px 11px",
                    borderRadius: 11,
                    background: selected ? "rgba(64, 148, 120, 0.38)" : "rgba(255, 255, 255, 0.05)",
                    border: selected
                      ? "1px solid rgba(145, 234, 209, 0.65)"
                      : "1px solid rgba(255, 255, 255, 0.12)",
                  }}
                >
                  <button
                    type="button"
                    disabled={!filterable}
                    onClick={() => setActiveFilter((prev) => (prev === d.domain ? "all" : d.domain))}
                    title={filterable ? tr("Show this domain's actions below", "اعرض إجراءات هذا الجزء بالأسفل") : undefined}
                    style={{
                      all: "unset",
                      display: "block",
                      width: "100%",
                      cursor: filterable ? "pointer" : "default",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", fontWeight: 700, fontSize: 11.5 }}>
                      <span>{d.label}</span>
                      <span style={{ color: "#91ead1" }}>{scorePending ? "…" : `${d.score_percent.toFixed(0)}%`}</span>
                    </div>
                    <div style={{ fontSize: 10.5, color: "#bfd4c8", marginTop: 3 }}>
                      {tr("Weight", "الوزن")} {d.weight.toFixed(0)}%
                      {hasEssentials
                        ? ` · ${tr("Essential items", "البنود الأساسية")} ${d.essential_done} / ${d.essential_total}`
                        : ""}
                    </div>
                  </button>
                  {d.items.length > 0 ? (
                    <ul style={{ margin: "6px 0 0", paddingInlineStart: 16, fontSize: 10.8, color: "#dcebe2" }}>
                      {d.items.map((i) => (
                        <li key={i.item_id} style={{ marginBottom: 3, listStyle: "none" }}>
                          <span
                            style={{ color: i.partial ? "#ffd98a" : i.done ? "#9ef5d2" : "#ffb4ac" }}
                            title={i.partial ? tr("Partly done", "مُنجز جزئيًا") : undefined}
                          >
                            {i.partial ? "◐" : i.done ? "✓" : "✕"}
                          </span>{" "}
                          {i.label || i.item_id.replace(/_/g, " ")}
                          {i.evidence && i.evidence !== i.label ? (
                            <div dir="auto" style={{ color: "#bfd4c8", fontStyle: "italic" }}>
                              {/* "(whole conversation)" is a note, not a quote */}
                              {i.evidence.startsWith("(") ? i.evidence : `“${i.evidence}”`}
                            </div>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Final Diagnosis Highlight Box */}
      <div
        style={{
          marginTop: 14,
          padding: 13,
          borderRadius: 12,
          background: diagMeta.bg,
          border: `1px solid ${diagMeta.border}`,
        }}
      >
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 8 }}>
          <strong>
            {tr("Final Diagnosis Evaluation", "تقييم التشخيص النهائي")}:{" "}
            <span style={{ color: diagMeta.text }}>{language === "ar" ? diagMeta.labelAr : diagMeta.label}</span>
          </strong>
          <span
            style={{
              padding: "2px 8px",
              borderRadius: 999,
              fontSize: 10,
              fontWeight: 700,
              background: PRIORITY_META.critical.bg,
              color: PRIORITY_META.critical.color,
            }}
          >
            {tr("PRIORITY: CRITICAL", "الأولوية: حرجة")}
          </span>
        </div>
        <div style={{ marginTop: 6, fontSize: 12 }}>
          <span>
            <strong>{tr("Submitted:", "تشخيصك:")}</strong>{" "}
            {report.diagnosis_evaluation.submitted_diagnosis || tr("Not submitted", "لم يُكتب")}
          </span>
          {report.diagnosis_evaluation.expected_diagnosis && (
            <>
              {" · "}
              <span>
                <strong>{tr("Expected:", "التشخيص المرجعي:")}</strong>{" "}
                {report.diagnosis_evaluation.expected_diagnosis}
              </span>
            </>
          )}
        </div>
        <p style={{ margin: "6px 0 0", fontSize: 12, color: "#eef6f0" }}>
          {report.diagnosis_evaluation.explanation}
        </p>
      </div>

      {/* Strengths & Improvements */}
      {(report.strengths.length > 0 || report.areas_for_improvement.length > 0) && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
            gap: 10,
            marginTop: 14,
          }}
        >
          {report.strengths.length > 0 && (
            <div style={{ padding: 11, borderRadius: 11, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(118,226,185,0.25)" }}>
              <strong style={{ color: "#9ef5d2", fontSize: 12 }}>{tr("Clinical Strengths", "نقاط القوة")}</strong>
              <ul style={{ margin: "6px 0 0", paddingInlineStart: 18, color: "#dcebe2", fontSize: 11.5 }}>
                {report.strengths.map((s, i) => <li key={i} style={{ marginBottom: 3 }}>{s}</li>)}
              </ul>
            </div>
          )}
          {report.areas_for_improvement.length > 0 && (
            <div style={{ padding: 11, borderRadius: 11, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(245,200,115,0.28)" }}>
              <strong style={{ color: "#ffe3a3", fontSize: 12 }}>{tr("Areas for Improvement", "نقاط التحسين")}</strong>
              <ul style={{ margin: "6px 0 0", paddingInlineStart: 18, color: "#dcebe2", fontSize: 11.5 }}>
                {report.areas_for_improvement.map((s, i) => <li key={i} style={{ marginBottom: 3 }}>{s}</li>)}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Chronological Action-by-Action Log with Priority & Citations */}
      <div style={{ marginTop: 18 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 9 }}>
          <strong style={{ fontSize: 14 }}>
            {tr("Action-by-Action Clinical Log & Evidence", "سجل الإجراءات بالتفصيل والمراجع")} ({filteredActions.length})
          </strong>
          {activeFilter !== "all" && (
            <button
              type="button"
              onClick={() => setActiveFilter("all")}
              style={{
                border: "1px solid rgba(145,234,209,0.45)",
                background: "transparent",
                borderRadius: 8,
                padding: "3px 9px",
                fontSize: 11,
                color: "#91ead1",
              }}
            >
              {tr("Show All Actions", "عرض كل الإجراءات")}
            </button>
          )}
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {filteredActions.map((act) => {
            const st = STATUS_META[act.evaluation_status];
            const pr = PRIORITY_META[act.priority_level];
            return (
              <article
                key={act.action_id}
                style={{
                  padding: 12,
                  borderRadius: 12,
                  background: "rgba(255, 255, 255, 0.04)",
                  border: `1px solid ${st.border}`,
                }}
              >
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                  <StatusIcon status={act.evaluation_status} />
                  <strong style={{ flex: 1, minWidth: 180, fontSize: 13 }}>
                    #{act.sequence_index}. {act.action_name}
                  </strong>
                  <span
                    style={{
                      padding: "2px 8px",
                      borderRadius: 999,
                      fontSize: 10,
                      fontWeight: 700,
                      background: pr.bg,
                      color: pr.color,
                    }}
                  >
                    {language === "ar" ? `الأولوية: ${pr.labelAr}` : `${pr.label} PRIORITY`}
                  </span>
                  <span
                    style={{
                      padding: "2px 9px",
                      borderRadius: 999,
                      fontSize: 10.5,
                      fontWeight: 700,
                      background: st.bg,
                      color: st.text,
                    }}
                  >
                    {language === "ar" ? st.labelAr : st.label}
                  </span>
                  {typeof act.elapsed_seconds === "number" && (
                    <small style={{ display: "inline-flex", alignItems: "center", gap: 3, color: "#b7cec2", fontSize: 10.5 }}>
                      <Clock size={11} /> +{Math.round(act.elapsed_seconds)}s
                    </small>
                  )}
                </div>

                <div style={{ marginTop: 5, fontSize: 11, color: "#b7cec2" }}>
                  <span>{act.clinical_context}</span>
                  {" · "}
                  <span><strong>{tr("Expected:", "المتوقع:")}</strong> {act.expected_status}</span>
                </div>

                {!act.timing_appropriate && act.timing_note && (
                  <p style={{ margin: "6px 0 0", color: "#ffd996", fontSize: 11.5 }}>
                    ⚠ <strong>{tr("Timing / Sequence:", "التوقيت / الترتيب:")}</strong> {act.timing_note}
                  </p>
                )}

                <p style={{ margin: "6px 0 3px", fontSize: 12, color: "#eef6f0", lineHeight: 1.5 }}>
                  {act.explanation}
                </p>
                <p style={{ margin: 0, fontSize: 11, color: "#c2d8cc" }}>
                  <strong>{tr("Clinical Importance:", "الأهمية الإكلينيكية:")}</strong> {act.clinical_importance}
                </p>

                {act.related_findings && (
                  <p style={{ margin: "4px 0 0", fontSize: 11, color: "#9ee5ca" }}>
                    <strong>{tr("Recorded Result / Response:", "النتيجة / الرد المسجل:")}</strong> {act.related_findings}
                  </p>
                )}

                {act.references.map((ref, i) => (
                  <ReferenceCard key={`${act.action_id}-${ref.chunk_id}-${i}`} reference={ref} ar={language === "ar"} />
                ))}
              </article>
            );
          })}
        </div>
      </div>

      {/* Missed Essential / High-Priority Actions */}
      {report.missed_critical_and_high_actions.length > 0 && (
        <div style={{ marginTop: 18 }}>
          <strong style={{ fontSize: 14, color: "#ffd29d" }}>
            {tr("Missed Essential Clinical Actions", "إجراءات أساسية لم يتم تنفيذها")} ({report.missed_critical_and_high_actions.length})
          </strong>
          <div style={{ display: "flex", flexDirection: "column", gap: 9, marginTop: 8 }}>
            {report.missed_critical_and_high_actions.map((m) => {
              const pr = PRIORITY_META[m.priority_level];
              return (
                <div
                  key={m.item_id}
                  style={{
                    padding: 11,
                    borderRadius: 11,
                    background: "rgba(155, 62, 48, 0.18)",
                    border: "1px solid rgba(255, 160, 132, 0.38)",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                    <strong>
                      {m.volunteered && (
                        <span style={{ color: "#ffd98a" }} title={tr("Mentioned by the caregiver", "ذكرته الأم/المرافق")}>◐ </span>
                      )}
                      {m.action_name}
                    </strong>
                    <span
                      style={{
                        padding: "2px 8px",
                        borderRadius: 999,
                        fontSize: 10,
                        fontWeight: 700,
                        background: pr.bg,
                        color: pr.color,
                      }}
                    >
                      {language === "ar" ? `الأولوية: ${pr.labelAr}` : `${pr.label} PRIORITY`}
                    </span>
                  </div>
                  <p style={{ margin: "5px 0 0", fontSize: 11.5, color: "#f0dfd9" }}>
                    {m.clinical_rationale}
                  </p>
                  {m.references.slice(0, 1).map((ref, i) => (
                    <ReferenceCard key={`${m.item_id}-${ref.chunk_id}-${i}`} reference={ref} ar={language === "ar"} />
                  ))}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {report.rag_sources_used.length > 0 && (
        <p style={{ margin: "14px 0 0", fontSize: 10.5, color: "#9eb8ab" }}>
          <strong>{tr("Evidence Knowledge Base:", "مصادر الأدلة الطبية:")}</strong>{" "}
          {report.rag_sources_used.join(" · ")}
        </p>
      )}
    </section>
  );
}
