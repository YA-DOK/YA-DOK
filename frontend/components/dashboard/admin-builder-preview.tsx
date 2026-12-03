"use client";

import { useEffect, useRef, useState } from "react";
import { AdminCaseSandbox } from "./admin-case-sandbox";

type Preview = {
  case_id: string;
  version_number: number;
  blueprint: Record<string, unknown>;
  quality_gate: Record<string, unknown> | null;
  audit_bundle_sha256: string;
  clinical_approval: boolean;
  publication_allowed: boolean;
  student_scoring_allowed: boolean;
};

type Props = {
  caseId: string;
  version: number;
  request: (path: string) => Promise<unknown>;
  arabic: boolean;
};

const sections = [
  ["meta", "Case overview", "نظرة عامة"],
  ["patient", "Patient information", "بيانات المريض"],
  ["persona", "Respondent persona", "شخصية المتحدث"],
  ["clinical_history", "Clinical history", "التاريخ المرضي"],
  ["physical_examination", "Physical examination", "الفحص السريري"],
  ["investigations", "Investigations", "التحاليل والأشعة"],
  ["ground_truth", "Private clinical reference", "المعلومات الطبية المرجعية"],
  ["educational_content", "Educational content", "المحتوى التعليمي"],
] as const;

function Value({ value, missing }: { value: unknown; missing: string }) {
  if (value === null || value === undefined || value === "") return <span>{missing}</span>;
  if (Array.isArray(value)) {
    if (!value.length) return <span>{missing}</span>;
    return <ol style={{ margin: "8px 0", paddingInlineStart: 22, listStyle: "decimal" }}>{value.map((item, i) => <li key={i} style={{ marginBottom: 10 }}><Value value={item} missing={missing} /></li>)}</ol>;
  }
  if (typeof value === "object") {
    const entries = Object.entries(value);
    if (!entries.length) return <span>{missing}</span>;
    return <dl style={{ margin: "8px 0", borderInlineStart: "1px solid currentColor", paddingInlineStart: 12 }}>{entries.map(([key, item]) => <div key={key} style={{ margin: "8px 0" }}><dt style={{ fontWeight: 650, fontSize: 13 }}><bdi>{key.replaceAll("_", " ")}</bdi></dt><dd style={{ margin: "3px 0 0", overflowWrap: "anywhere" }}><Value value={item} missing={missing} /></dd></div>)}</dl>;
  }
  return <bdi>{String(value)}</bdi>;
}

export function AdminBuilderPreview({ caseId, version, request, arabic }: Props) {
  const [data, setData] = useState<Preview | null>(null);
  const [sandbox, setSandbox] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(false);
  const inFlight = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const t = (en: string, ar: string) => arabic ? ar : en;
  const missing = t("Not supplied in this draft", "غير متوفر في المسودة");

  async function load() {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true); setError("");
    try {
      const result = await request(`/${encodeURIComponent(caseId)}/versions/${version}/builder-preview`) as Preview;
      if (result.case_id !== caseId || result.version_number !== version || result.blueprint?.schema_version !== "4.0") throw new Error("Unexpected draft response");
      if (mounted.current) setData(result);
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : "Preview unavailable");
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  }

  function download() {
    if (!data) return;
    const blob = new Blob([JSON.stringify(data.blueprint, null, 2) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${caseId.replace(/[^a-zA-Z0-9_-]/g, "_")}-v${version}-draft.json`;
    document.body.appendChild(anchor);
    anchor.click(); anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  if (sandbox) return <AdminCaseSandbox caseId={caseId} version={version} arabic={arabic} onExit={() => setSandbox(false)} />;

  return <div style={{ margin: "12px 0 20px", borderRadius: 16, padding: 16, border: "1px solid rgba(53,145,123,.35)" }}>
    <p><strong>{t("Blueprint V4 · version", "مخطط الحالة V4 · الإصدار")} {version}</strong></p>
    {!data && <button type="button" disabled={busy} onClick={() => void load()}>{busy ? t("Loading…", "جاري التحميل…") : t("View builder draft", "عرض تفاصيل المسودة")}</button>}
    {error && <p role="alert">{error}</p>}
    {data && <>
      <p role="note">{t("Private local draft. Not clinically approved. Missing values are not normal findings. No student access, publication or scoring.", "مسودة محلية خاصة وغير معتمدة طبيًا. البيانات الناقصة لا تعني نتائج طبيعية. لا نشر أو تقييم أو إتاحة للطلاب.")}</p>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", margin: "12px 0" }}>
        <button type="button" onClick={() => setSandbox(true)}>{t("Test in Sandbox", "تجربة الحالة في المحاكاة")}</button>
        <button type="button" onClick={download}>{t("Export draft JSON", "تحميل المسودة JSON")}</button>
        <button type="button" onClick={() => setData(null)}>{t("Hide preview", "إخفاء التفاصيل")}</button>
      </div>
      <div style={{ display: "grid", gap: 10 }}>
        {sections.map(([key, en, ar]) => <details className="yd-admin-approval" key={key} style={{ margin: 0, padding: 12 }}><summary>{t(en, ar)}</summary><Value value={data.blueprint[key]} missing={missing} /></details>)}
        <details className="yd-admin-approval" open style={{ margin: 0, padding: 12 }}><summary>{t("Quality gate & stored audit", "بوابة الجودة وسجل الأدلة")}</summary>
          <p>{t("Stored builder quality summary; not a clinical approval or proof of independent medical accuracy.", "ملخص الجودة المحفوظ، وليس اعتمادًا طبيًا أو إثباتًا لصحة المعلومات الطبية.")}</p>
          <Value value={data.quality_gate} missing={missing} />
          <small style={{ overflowWrap: "anywhere" }}>Bundle SHA-256: <bdi>{data.audit_bundle_sha256}</bdi></small>
          <p>{t("Source evidence, where present, is listed under the corresponding Blueprint fields. Raw model responses are not exposed.", "أدلة المصدر، إن وجدت، مع الحقول المقابلة في المخطط. لا تُعرض ردود الموديلات الخام.")}</p>
        </details>
      </div>
    </>}
  </div>;
}
