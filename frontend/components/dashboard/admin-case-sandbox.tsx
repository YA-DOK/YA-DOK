"use client";

import { useRef, useState } from "react";
import { createClient } from "@/lib/supabase/client";

type Item = { id: string; label: string };
type Started = {
  session_id: string; case_id: string; version: number;
  catalog: { examinations: Item[]; laboratory: Item[]; imaging: Item[] };
  respondent_role: string; language: string; chat_limit: number; chat_calls: number;
};
type Result = { kind: string; result: unknown; chat_calls: number; completed: boolean };
type Entry = { label: string; result: unknown };
type Kind = "chat" | "examination" | "investigation" | "complete";
const base = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function sandboxRequest(path: string, method: string, body?: unknown) {
  const { data: { session } } = await createClient().auth.getSession();
  if (!session?.access_token) throw new Error("Sign in again.");
  const response = await fetch(new URL(`/api/v1/admin/case-sandbox${path}`, base), {
    method, cache: "no-store", headers: { Authorization: `Bearer ${session.access_token}`, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(typeof data?.detail === "string" ? data.detail : `Sandbox HTTP ${response.status}`);
  }
  return response.json() as Promise<unknown>;
}

function Display({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") return <span>Not documented / غير مسجل</span>;
  if (Array.isArray(value)) return value.length ? <ul style={{ paddingInlineStart: 20 }}>{value.map((item, i) => <li key={i}><Display value={item} /></li>)}</ul> : <span>—</span>;
  if (typeof value === "object") return <dl>{Object.entries(value).map(([key, item]) => <div key={key} style={{ marginBlock: 5 }}><dt style={{ fontWeight: 650 }}>{key.replaceAll("_", " ")}</dt><dd style={{ marginInlineStart: 14 }}><Display value={item} /></dd></div>)}</dl>;
  return <bdi>{String(value)}</bdi>;
}

export function AdminCaseSandbox({ caseId, version, arabic, onExit }: { caseId: string; version: number; arabic: boolean; onExit: () => void }) {
  const [session, setSession] = useState<Started | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [question, setQuestion] = useState("");
  const [order, setOrder] = useState("");
  const [diagnosis, setDiagnosis] = useState("");
  const [plan, setPlan] = useState("");
  const [paid, setPaid] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState("");
  const running = useRef(false);
  const t = (en: string, ar: string) => arabic ? ar : en;
  async function run(fn: () => Promise<void>) {
    if (running.current) return;
    running.current = true; setBusy(true); setError("");
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : "Sandbox request failed"); }
    finally { running.current = false; setBusy(false); }
  }
  async function start() {
    await run(async () => {
      const result = await sandboxRequest("/start", "POST", { case_id: caseId, version }) as Started;
      if (result.case_id !== caseId || result.version !== version || !result.session_id) throw new Error("Unexpected sandbox response");
      setSession(result);
    });
  }
  async function action(kind: Kind, value: string) {
    if (!session || done || !value.trim()) return;
    await run(async () => {
      // Require a fresh explicit checkbox for every paid turn, even if it fails.
      if (kind === "chat") setPaid(false);
      const result = await sandboxRequest(`/${session.session_id}/action`, "POST", { kind, value, plan: kind === "complete" ? plan : "", authorize_paid: kind === "chat" && paid }) as Result;
      setEntries(old => [...old, { label: kind === "complete" ? t("Descriptive review", "مراجعة وصفية") : `${kind}: ${value}`, result: result.result }]);
      setSession(old => old ? { ...old, chat_calls: result.chat_calls } : old);
      if (kind === "chat") setQuestion("");
      setDone(result.completed);
    });
  }
  async function exit() {
    await run(async () => {
      try {
        if (session) await sandboxRequest(`/${session.session_id}`, "DELETE");
      } finally {
        // A lost/expired session must not trap the admin in this panel.
        onExit();
      }
    });
  }
  const group = (title: string, items: Item[], kind: "examination" | "investigation") => <section style={{ borderTop: "1px solid #418d7b55", paddingBlock: 12 }}><h3>{title}</h3><div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>{items.map(i => <button type="button" key={i.id} disabled={busy || done} onClick={() => void action(kind, i.id)}>{i.label}</button>)}{!items.length && <span>{t("No recorded options", "لا توجد خيارات مسجلة")}</span>}</div></section>;
  return <section style={{ border: "1px solid #418d7b88", borderRadius: 16, padding: 18, marginBlock: 12 }}>
    <span className="ydash-kicker">PRIVATE LOCAL SANDBOX / V4</span>
    <h2>{t("Test in Sandbox", "تجربة الحالة في المحاكاة")}</h2>
    <p role="note">{t("Synthetic draft only. Temporary admin session; no student access, publication or grading. No real patient data. Sessions expire after one hour or server restart.", "مسودة خيالية فقط. جلسة أدمن مؤقتة بلا نشر أو درجات أو إتاحة للطلاب. لا بيانات مرضى حقيقية. تنتهي بعد ساعة أو إعادة تشغيل السيرفر.")}</p>
    <button type="button" disabled={busy} onClick={() => void exit()}>{t("Close sandbox", "إغلاق المحاكاة")}</button>
    {error && <p role="alert">{error}</p>}
    {!session && <p><button type="button" disabled={busy} onClick={() => void start()}>{busy ? t("Starting…", "جاري التشغيل…") : t("Start private session", "ابدأ جلسة خاصة")}</button></p>}
    {session && <>
      <p><bdi>{session.case_id} · v{session.version} · {session.respondent_role} · {session.language}</bdi></p>
      <p>{t("AI chat: one paid request per authorized question, up to 12 attempts per session. No automatic retry. Failed attempts count toward the limit.", "كل سؤال مصرح به يستهلك طلب AI واحد، بحد أقصى 12 محاولة للجلسة. لا إعادة تلقائية، والمحاولات الفاشلة محسوبة.")} <bdi>{session.chat_calls}/{session.chat_limit}</bdi></p>
      <section style={{ borderTop: "1px solid #418d7b55", paddingBlock: 12 }}><h3>{t("Patient chat (single-turn)", "محادثة المريض (سؤال مستقل)")}</h3>
        <label>{t("Question", "السؤال")}<input value={question} maxLength={1000} disabled={busy || done} onChange={e => setQuestion(e.target.value)} /></label>
        <label className="yd-admin-check"><input type="checkbox" checked={paid} disabled={busy || done} onChange={e => setPaid(e.target.checked)} />{t("Authorize one paid model request", "أوافق على طلب AI مدفوع واحد")}</label>
        <button type="button" disabled={busy || done || !paid || !question.trim()} onClick={() => void action("chat", question)}>{t("Ask patient", "اسأل المريض")}</button>
      </section>
      {group(t("Vital signs & examination", "العلامات الحيوية والفحص"), session.catalog.examinations, "examination")}
      {group(t("Laboratory tests", "التحاليل"), session.catalog.laboratory, "investigation")}
      {group(t("Imaging reports", "تقارير الأشعة"), session.catalog.imaging, "investigation")}
      <section><label>{t("Other investigation (test missing data)", "فحص آخر لاختبار نقص البيانات")}<input value={order} maxLength={120} disabled={busy || done} onChange={e => setOrder(e.target.value)} /></label><button type="button" disabled={busy || done || !order.trim()} onClick={() => void action("investigation", order)}>{t("Request", "اطلب")}</button></section>
      <section style={{ borderTop: "1px solid #418d7b55", paddingBlock: 12 }}><h3>{t("Session activity", "نتائج الجلسة")}</h3>{entries.map((entry, i) => <div key={i} className="ydash-glass" style={{ marginBlock: 8, padding: 12, borderRadius: 10 }}><strong><bdi>{entry.label}</bdi></strong><Display value={entry.result} /></div>)}</section>
      {!done && <section><h3>{t("Finish without grading", "إنهاء بدون تقييم")}</h3><label>{t("Your diagnosis", "تشخيصك")}<input value={diagnosis} maxLength={1000} disabled={busy} onChange={e => setDiagnosis(e.target.value)} /></label><label>{t("Your plan (optional)", "الخطة (اختياري)")}<input value={plan} maxLength={2000} disabled={busy} onChange={e => setPlan(e.target.value)} /></label><button type="button" disabled={busy || !diagnosis.trim()} onClick={() => void action("complete", diagnosis)}>{t("Complete & review", "إنهاء ومراجعة")}</button></section>}
      {done && <p role="status">{t("Completed — review only, not graded.", "تم الإنهاء — مراجعة فقط بلا درجات.")}</p>}
    </>}
  </section>;
}
