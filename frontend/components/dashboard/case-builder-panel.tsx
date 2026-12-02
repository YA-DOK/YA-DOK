"use client";

import Link from "next/link";
import { useRef, useState } from "react";
import { getAccessToken } from "@/lib/supabase/client";
import { translated, useDashboardUI } from "./dashboard-ui";

const MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const LIMIT = 2 * 1024 * 1024;
const BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const SAMPLE = "/case-builder/synthetic_demo.xlsx";
const COMPLETE_SAMPLE = "/case-builder/synthetic_complete_demo.xlsx";

type Preflight = {status: string; case_count: number; fragment_count: number; planned_extraction_calls: number; model_calls: number; stored: boolean};
type Diagnostic = {case_index: number; status: string; reason?: string; error_type?: string; flags: string[]; attempts: {phase: string; finish_reason?: string; error_code?: string; error_type?: string; http_status?: number}[]; publication_blockers: string[]};
type Demo = {diagnostics?: Diagnostic[]; status: string; case_count: number; extraction_calls: number; verification_calls: number; stored: boolean; cases: {case_id: string; version_number: number; status: string; unchanged: boolean}[]};

async function send<T>(action: "preflight" | "run-demo", file: File): Promise<T> {
  const token = await getAccessToken();
  const response = await fetch(new URL(`/api/v1/admin/case-builder/${action}`, BASE), {
    method: "POST", cache: "no-store", headers: {
      Authorization: `Bearer ${token}`, "Content-Type": MIME,
      "x-case-builder-confirm": action === "preflight" ? "authorized-local-data" : "synthetic-live-demo",
    }, body: file,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(typeof data?.detail === "string" ? data.detail : `HTTP ${response.status}`);
  }
  return await response.json() as T;
}

export function CaseBuilderPanel() {
  const { locale } = useDashboardUI();
  const t = (ar: string, en: string) => translated(locale, ar, en);
  const [file, setFile] = useState<File | null>(null);
  const [sample, setSample] = useState(false);
  const [authorized, setAuthorized] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [preview, setPreview] = useState<Preflight | null>(null);
  const [result, setResult] = useState<Demo | null>(null);
  const [busy, setBusy] = useState<"sample" | "preflight" | "run-demo" | null>(null);
  const [error, setError] = useState("");
  const lock = useRef(false);
  const input = useRef<HTMLInputElement>(null);

  function select(next: File | null, isSample = false) {
    setPreview(null); setResult(null); setError(""); setConfirmed(false);
    setAuthorized(false); setSample(false); setFile(null);
    if (!next) return;
    if (!next.name.toLowerCase().endsWith(".xlsx") || !next.size || next.size > LIMIT) {
      setError(t("اختر ملف Excel بصيغة XLSX وحجم لا يتجاوز 2 MB.", "Choose a nonempty XLSX workbook up to 2 MB.")); return;
    }
    setFile(next); setSample(isSample);
  }

  async function action(kind: "sample" | "preflight" | "run-demo", sampleUrl = SAMPLE) {
    if (lock.current) return;
    if (kind !== "sample" && (!file || !authorized)) return;
    if (kind === "run-demo" && (!sample || !preview || preview.status !== "extraction_ready" || !confirmed || result)) return;
    lock.current = true; setBusy(kind); setError("");
    try {
      if (kind === "sample") {
        const response = await fetch(sampleUrl, {cache: "no-store"});
        if (!response.ok) throw new Error("Sample workbook unavailable");
        const blob = await response.blob();
        if (input.current) input.current.value = "";
        select(new File([blob], sampleUrl === COMPLETE_SAMPLE ? "synthetic_complete_demo.xlsx" : "synthetic_demo.xlsx", {type: MIME}), true);
      } else if (kind === "preflight" && file) {
        setPreview(null); setResult(null); setConfirmed(false);
        setPreview(await send<Preflight>(kind, file));
      } else if (file) {
        setConfirmed(false);
        setResult(await send<Demo>(kind, file));
      }
    } catch (e) {
      const message = e instanceof Error ? e.message : "Request failed";
      setError(kind === "run-demo" ? `${message}. ${t("راجع سجل الخادم قبل إعادة التشغيل؛ ربما تم إرسال طلبات مدفوعة.", "Check server logs before retrying; paid requests may have been sent.")}` : message);
    } finally { lock.current = false; setBusy(null); }
  }

  return <div className="yd-admin-root yd-builder" aria-busy={busy !== null}>
    <div className="yd-admin-head"><div><span className="ydash-kicker">CASE MANAGEMENT / CASE BUILDER</span><h1>{t("بناء الحالات الطبية", "Clinical Case Builder")}</h1><p>{t("تحويل بيانات الحالات إلى مسودات منظمة قابلة للمراجعة.", "Transform source workbooks into structured, reviewable drafts.")}</p></div><Link href="/dashboard/admin/cases" className="ydash-outline-action">{t("إدارة الحالات", "Case management")}</Link></div>
    <div className="yd-admin-notice" role="note">{t("بيئة اختبار محلية. الفحص لا يستدعي الموديلات، والتشغيل الحي متاح فقط للملف الخيالي المرفق. لا نشر أو تقييم للطلاب.", "Local sandbox. Preflight never calls AI. Live processing accepts only the supplied fictional workbooks. No publication or student scoring.")}</div>
    <section className="yd-builder-card ydash-glass"><span className="ydash-kicker">01 / SOURCE</span><h2>{t("اختر مصدر البيانات", "Choose a source")}</h2>
      <div className="yd-builder-source"><label className="yd-builder-upload"><strong>Excel / XLSX</strong><span>{t("ملف مصرح بمعالجته محليًا، حتى 2 MB", "Authorized local workbook, up to 2 MB")}</span><input ref={input} type="file" accept=".xlsx" disabled={!!busy} onChange={e=>select(e.target.files?.[0]??null)} /></label><div className="yd-builder-upload"><strong>Google Sheets</strong><span>{t("صدّر الشيت بصيغة Excel ثم ارفعه هنا. الربط المباشر غير متاح بعد.", "Export as Microsoft Excel and upload here. Direct connection is not enabled yet.")}</span></div></div>
      <div className="yd-builder-actions"><button type="button" disabled={!!busy} onClick={()=>void action("sample")}>{t("استخدام حالة خيالية جاهزة", "Use fictional demo workbook")}</button><a href={SAMPLE} download>{t("تحميل الملف التجريبي", "Download demo workbook")}</a><button type="button" disabled={!!busy} onClick={()=>void action("sample", COMPLETE_SAMPLE)}>{t("استخدام حالة خيالية متكاملة", "Use complete fictional workbook")}</button><a href={COMPLETE_SAMPLE} download>{t("تحميل الحالة المتكاملة", "Download complete workbook")}</a></div>
      {file&&<p className="yd-builder-selected">{t("الملف المختار", "Selected workbook")}: <bdi>{file.name}</bdi>{sample?" · Synthetic demo":""}</p>}
      <label className="yd-builder-check"><input type="checkbox" disabled={!file||!!busy} checked={authorized} onChange={e=>{setAuthorized(e.target.checked);setConfirmed(false);}}/>{t("أؤكد أن معالجة الملف محليًا مصرح بها.", "I confirm local processing of this workbook is authorized.")}</label>
      <button type="button" disabled={!file||!authorized||!!busy} onClick={()=>void action("preflight")}>{t("فحص وتجهيز الملف", "Prepare & validate workbook")}</button>
    </section>
    {busy&&<div className="yd-admin-notice" role="status">{busy==="run-demo"?t("المعالجة الحية جارية. لا تغلق الصفحة أو تكرر الطلب.", "Live pipeline running. Keep this page open; do not submit again."):t("جاري تجهيز الملف…", "Preparing workbook…")}</div>}
    {error&&<div className="yd-admin-notice yd-admin-error" role="alert">{error}</div>}
    {preview&&<section className="yd-builder-card ydash-glass"><span className="ydash-kicker">02 / PREFLIGHT</span><h2>{t("نتيجة التجهيز", "Preparation result")}</h2><p role="status">{preview.status}</p><div className="yd-builder-metrics">{[[t("الحالات", "Cases"),preview.case_count],[t("الأجزاء النصية", "Fragments"),preview.fragment_count],[t("طلبات الاستخراج المتوقعة", "Planned extraction calls"),preview.planned_extraction_calls],[t("طلبات AI المنفذة", "AI calls made"),preview.model_calls]].map(([label,value])=><div key={label}><small>{label}</small><strong>{value}</strong></div>)}</div></section>}
    {preview&&<section className="yd-builder-card ydash-glass"><span className="ydash-kicker">03 / LIVE DEMO</span><h2>{t("تشغيل المعالجة الحية", "Run live pipeline")}</h2><p>{t("التشغيل يرسل حتى طلبين للملف البسيط أو 6 طلبات للملف المتكامل (2 استخراج و4 تحقق كحد أقصى)، والحفظ محلي فقط.", "Runs up to 2 paid model requests for the basic fixture or 6 for the complete fixture (2 extraction + up to 4 verification). Saves only in local PostgreSQL.")}</p>{!sample&&<p>{t("استخدم الملف الخيالي الجاهز لتفعيل التشغيل الحي.", "Load the supplied fictional demo to enable live processing.")}</p>}
      <label className="yd-builder-check"><input type="checkbox" disabled={!sample||!authorized||!!busy||!!result||preview.status!=="extraction_ready"} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>{t("أوافق على تكلفة الطلبات وتشغيل الحالة الخيالية.", "I authorize paid requests for this fictional demo.")}</label><button type="button" disabled={!sample||!authorized||!confirmed||!!busy||!!result||preview.status!=="extraction_ready"} onClick={()=>void action("run-demo")}>{t("تشغيل الموديلات وحفظ المسودة", "Run models & save draft")}</button>
    </section>}
    {result&&<section className="yd-builder-card ydash-glass"><span className="ydash-kicker">04 / RESULT</span><h2>{t("نتيجة المعالجة", "Pipeline outcome")}</h2><p role="status">{result.status} · {result.stored?t("تم الحفظ محليًا", "Saved locally"):t("لم يتم الحفظ", "Not saved")}</p><div className="yd-builder-metrics"><div><small>Extraction calls</small><strong>{result.extraction_calls}</strong></div><div><small>Verification calls</small><strong>{result.verification_calls}</strong></div><div><small>Cases</small><strong>{result.case_count}</strong></div><div><small>Published</small><strong>0</strong></div></div>{result.diagnostics?.map(d=><div key={d.case_index} className="yd-admin-version"><div><strong>{t("تفاصيل المعالجة", "Processing diagnostics")} · {d.case_index}</strong><p>{d.status}</p>{[d.reason,d.error_type,...d.flags].filter(Boolean).map((code,index)=><small key={index}>{code}</small>)}{d.attempts.map((a,index)=><small key={index}>{a.phase}: {[a.finish_reason,a.error_code,a.error_type,a.http_status].filter(Boolean).join(" · ") || "—"}</small>)}{d.publication_blockers.length>0&&<><strong>{t("موانع النشر", "Publication blockers")}</strong>{d.publication_blockers.map((code,index)=><small key={index}>{code}</small>)}</>}</div></div>)}{result.cases.map(c=><div key={c.case_id} className="yd-admin-version"><div><strong><bdi>{c.case_id}</bdi></strong><small>v{c.version_number} · {c.status} · {c.unchanged?"Existing draft":"Saved version"}</small></div></div>)}<p>{t("المسودات في قاعدة الاختبار المنفصلة، وقد لا تظهر في مكتبة الأدمن الحالية. الاعتماد والنشر غير متاحين.", "Drafts are in the separate test database and may not appear in the current admin library. Approval and publication are disabled.")}</p></section>}
  </div>;
}
