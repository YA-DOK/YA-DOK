"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { createClient } from "@/lib/supabase/client";
import { translated, useDashboardUI } from "./dashboard-ui";

// Review of the evaluator reference library. Students only ever see quotes
// approved here; every quote is verbatim lines of an imported book.

type Status = "proposed" | "approved" | "rejected" | "stale";
type Quote = {
  id: string; diagnosis_key: string; item_key: string; item_label: string; item_label_ar: string;
  status: Status; generic: boolean; source_title: string; source_type: string; chapter: string | null;
  section: string | null; page_start: number | null; page_end: number | null; chunk_id: string;
  lines: string[]; proposed_by: string; note: string | null; reviewer_name: string | null; reviewed_at: string | null;
  agreeing_sources?: string[];
};
type Item = { item_key: string; item_label: string; item_label_ar: string; quotes: Quote[] };
type Library = { diagnosis_key: string; items: Item[] };
type Diagnosis = { diagnosis_key: string; label: string; case_codes: string[]; counts: Record<string, number> };
type Chunk = {
  chunk_id: string; source_title: string; chapter: string | null; section: string | null;
  page_start: number | null; page_end: number | null; lines: string[];
  previous_chunk_id: string | null; next_chunk_id: string | null;
};
type Notice = { text: string; error: boolean } | null;

const baseUrl = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const { data: { session } } = await createClient().auth.getSession();
  if (!session?.access_token) throw new Error("Your session has expired. Sign in again.");
  const res = await fetch(new URL(`/api/v1/admin/references${path}`, baseUrl), {
    method, cache: "no-store",
    headers: { Authorization: `Bearer ${session.access_token}`, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const result: unknown = await res.json().catch(() => null);
    const detail = result && typeof result === "object" && "detail" in result ? (result as { detail: unknown }).detail : null;
    throw new Error(typeof detail === "string" ? detail : `Request failed (HTTP ${res.status})`);
  }
  return res.json() as Promise<T>;
}

function pages(q: { page_start: number | null; page_end: number | null }): string {
  if (q.page_start == null) return "";
  return q.page_end == null || q.page_end === q.page_start ? `p. ${q.page_start}` : `pp. ${q.page_start}-${q.page_end}`;
}

const STATUS_TEXT: Record<Status, [string, string]> = {
  proposed: ["مقترح", "Proposed"],
  approved: ["متوافق عليه", "Approved"],
  rejected: ["مرفوض", "Rejected"],
  stale: ["محتاج مراجعة تاني", "Needs review again"],
};

function LinePicker({ lines, picked, onToggle, name }: {
  lines: string[]; picked: boolean[]; onToggle: (i: number) => void; name: string;
}) {
  return <ol className="yd-ref-lines">{lines.map((ln, i) => <li key={`${name}-${i}`}>
    <label><input type="checkbox" checked={picked[i] ?? false} onChange={() => onToggle(i)} aria-label={`Line ${i + 1}`} />
      <span dir="ltr">{ln}</span></label>
  </li>)}</ol>;
}

function Agreement({ sources, t }: { sources: string[]; t: (ar: string, en: string) => string }) {
  const n = new Set(sources).size;
  if (n === 0) return null;
  const strong = n >= 2;
  return <span className={`yd-ref-agree ${strong ? "yd-ref-agree-strong" : ""}`} title={sources.join(", ")}>
    {strong ? t(`قوي: ${n} مصادر متفقة`, `Strong: ${n} sources agree`) : t("مصدر واحد", "Single source")}
  </span>;
}

function QuoteCard({ quote, busy, onReview, onReplace, t }: {
  quote: Quote; busy: boolean; t: (ar: string, en: string) => string;
  onReview: (q: Quote, action: "approve" | "reject" | "reopen", lines?: string[], generic?: boolean) => void;
  onReplace: (q: Quote) => void;
}) {
  const [picked, setPicked] = useState<boolean[]>(() => quote.lines.map(() => true));
  const [generic, setGeneric] = useState(quote.generic);
  const chosen = quote.lines.filter((_, i) => picked[i]);
  const where = [quote.source_title, quote.chapter, quote.section, pages(quote)].filter(Boolean).join(" · ");
  return <article className={`yd-ref-quote yd-ref-${quote.status}`}>
    <header>
      <strong className={`yd-admin-pill yd-ref-pill-${quote.status}`}>{t(...STATUS_TEXT[quote.status])}</strong>
      <span dir="ltr">{where}</span>
      {quote.generic && <em>{t("عام لكل التشخيصات", "All diagnoses")}</em>}
      <Agreement sources={quote.agreeing_sources ?? []} t={t} />
    </header>
    <LinePicker name={quote.id} lines={quote.lines} picked={picked}
      onToggle={i => setPicked(p => p.map((v, j) => (j === i ? !v : v)))} />
    <p className="yd-ref-meta">
      {t("اقترحه", "Suggested by")}: {quote.proposed_by}
      {quote.note ? ` · ${quote.note}` : ""}
      {quote.reviewer_name ? ` · ${t("راجعه", "Reviewed by")} ${quote.reviewer_name}` : ""}
    </p>
    <div className="yd-ref-actions">
      {quote.status !== "approved" && <>
        <label className="yd-admin-check"><input type="checkbox" checked={generic} onChange={e => setGeneric(e.target.checked)} />
          {t("عام لكل التشخيصات", "Use for all diagnoses")}</label>
        <button disabled={busy || chosen.length === 0} onClick={() => onReview(quote, "approve", chosen, generic)}>
          {chosen.length === quote.lines.length ? t("موافقة", "Approve") : t(`موافقة على ${chosen.length} سطر`, `Approve ${chosen.length} line(s)`)}
        </button>
      </>}
      {quote.status !== "rejected" && <button className="yd-ref-secondary" disabled={busy} onClick={() => onReview(quote, "reject")}>{t("رفض", "Reject")}</button>}
      {quote.status !== "proposed" && <button className="yd-ref-secondary" disabled={busy} onClick={() => onReview(quote, "reopen")}>{t("إرجاع لمقترح", "Back to proposed")}</button>}
      <button className="yd-ref-secondary" disabled={busy} onClick={() => onReplace(quote)}>{t("اختار فقرة تانية", "Pick another passage")}</button>
    </div>
  </article>;
}

function PassagePicker({ start, diagnosisKey, itemKey, replaces, busy, onPick, onClose, t }: {
  start: string | null; diagnosisKey: string; itemKey: string; replaces: string | null; busy: boolean;
  t: (ar: string, en: string) => string;
  onPick: (body: { diagnosis_key: string; item_key: string; chunk_id: string; lines: string[]; replaces: string | null }) => void;
  onClose: () => void;
}) {
  const [chunk, setChunk] = useState<Chunk | null>(null);
  const [results, setResults] = useState<Chunk[]>([]);
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<boolean[]>([]);
  const [error, setError] = useState<string | null>(null);
  const open = useCallback(async (id: string) => {
    setError(null);
    try { const c = await request<Chunk>(`/chunks/${encodeURIComponent(id)}`); setChunk(c); setPicked(c.lines.map(() => false)); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not open the passage"); }
  }, []);
  useEffect(() => { if (start) { const f = requestAnimationFrame(() => { void open(start); }); return () => cancelAnimationFrame(f); } }, [start, open]);
  async function search() {
    setError(null);
    try { setResults(await request<Chunk[]>(`/search?q=${encodeURIComponent(query)}`)); }
    catch (e) { setError(e instanceof Error ? e.message : "Search failed"); }
  }
  const chosen = chunk ? chunk.lines.filter((_, i) => picked[i]) : [];
  return <section className="yd-ref-picker ydash-glass" aria-label={t("اختيار فقرة", "Pick a passage")}>
    <div className="yd-admin-detail-head"><h3>{t("اختار سطور من الكتاب", "Pick lines from the books")}</h3><button onClick={onClose}>{t("قفل", "Close")}</button></div>
    <div className="yd-ref-search">
      <input dir="ltr" value={query} placeholder={t("ابحث في الكتاب (بالإنجليزي)", "Search the books (English)")} onChange={e => setQuery(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter" && query.trim().length > 1) void search(); }} />
      <button disabled={query.trim().length < 2} onClick={() => void search()}>{t("بحث", "Search")}</button>
    </div>
    {error && <div role="alert" className="yd-admin-notice yd-admin-error">{error}</div>}
    {results.length > 0 && <ul className="yd-ref-results">{results.map(r => <li key={r.chunk_id}>
      <button className="yd-ref-secondary" onClick={() => void open(r.chunk_id)}>{[r.source_title, r.chapter, r.section, pages(r)].filter(Boolean).join(" · ")}</button>
      <small dir="ltr">{r.lines.slice(0, 2).join(" ")}</small>
    </li>)}</ul>}
    {chunk && <div className="yd-ref-chunk">
      <div className="yd-ref-chunk-head">
        <button className="yd-ref-secondary" disabled={!chunk.previous_chunk_id} onClick={() => chunk.previous_chunk_id && void open(chunk.previous_chunk_id)}>{t("الجزء اللي قبله", "Previous part")}</button>
        <span dir="ltr">{[chunk.source_title, chunk.chapter, chunk.section, pages(chunk)].filter(Boolean).join(" · ")}</span>
        <button className="yd-ref-secondary" disabled={!chunk.next_chunk_id} onClick={() => chunk.next_chunk_id && void open(chunk.next_chunk_id)}>{t("الجزء اللي بعده", "Next part")}</button>
      </div>
      <LinePicker name={chunk.chunk_id} lines={chunk.lines} picked={picked} onToggle={i => setPicked(p => p.map((v, j) => (j === i ? !v : v)))} />
      <button disabled={busy || chosen.length === 0}
        onClick={() => onPick({ diagnosis_key: diagnosisKey, item_key: itemKey, chunk_id: chunk.chunk_id, lines: chosen, replaces })}>
        {t(`موافقة على ${chosen.length} سطر`, `Approve ${chosen.length} selected line(s)`)}
      </button>
    </div>}
  </section>;
}

export function AdminReferences() {
  const { locale } = useDashboardUI();
  const t = useCallback((ar: string, en: string) => translated(locale, ar, en), [locale]);
  const [diagnoses, setDiagnoses] = useState<Diagnosis[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [library, setLibrary] = useState<Library | null>(null);
  const [notice, setNotice] = useState<Notice>(null);
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState<"all" | "todo">("all");
  const [picker, setPicker] = useState<{ item: string; start: string | null; replaces: string | null } | null>(null);
  const [caseCode, setCaseCode] = useState("");
  const [useLlm, setUseLlm] = useState(true);
  const mounted = useRef(true);

  const loadDiagnoses = useCallback(async () => {
    try {
      const list = await request<Diagnosis[]>("/diagnoses");
      if (!mounted.current) return;
      setDiagnoses(list);
      setSelected(s => s || list[0]?.diagnosis_key || "");
    } catch (e) { if (mounted.current) setNotice({ text: e instanceof Error ? e.message : "Could not load", error: true }); }
  }, []);
  const loadLibrary = useCallback(async (key: string) => {
    if (!key) return;
    try { const lib = await request<Library>(`?diagnosis_key=${encodeURIComponent(key)}`); if (mounted.current) setLibrary(lib); }
    catch (e) { if (mounted.current) setNotice({ text: e instanceof Error ? e.message : "Could not load", error: true }); }
  }, []);
  useEffect(() => { mounted.current = true; const f = requestAnimationFrame(() => { void loadDiagnoses(); }); return () => { mounted.current = false; cancelAnimationFrame(f); }; }, [loadDiagnoses]);
  useEffect(() => { const f = requestAnimationFrame(() => { void loadLibrary(selected); }); return () => cancelAnimationFrame(f); }, [selected, loadLibrary]);

  async function act(run: () => Promise<unknown>, ok: string) {
    setBusy(true); setNotice(null);
    try { await run(); setNotice({ text: ok, error: false }); await loadLibrary(selected); await loadDiagnoses(); }
    catch (e) { setNotice({ text: e instanceof Error ? e.message : "Request failed", error: true }); }
    finally { setBusy(false); }
  }
  const review = (q: Quote, action: "approve" | "reject" | "reopen", lines?: string[], generic?: boolean) =>
    void act(() => request(`/${encodeURIComponent(q.id)}/review`, "POST", { action, lines, generic }),
      action === "approve" ? t("اتوافق على المرجع.", "Quote approved.") : action === "reject" ? t("اترفض المرجع.", "Quote rejected.") : t("رجع مقترح.", "Back to proposed."));
  const pick = (body: { diagnosis_key: string; item_key: string; chunk_id: string; lines: string[]; replaces: string | null }) =>
    void act(async () => { await request("", "POST", { ...body, approve: true }); setPicker(null); }, t("اتحفظ المرجع الجديد واتوافق عليه.", "New quote saved and approved."));
  const propose = () => void act(async () => {
    const r = await request<{ diagnosis_key: string; proposed: number }>("/propose", "POST", { case_code: caseCode.trim(), use_llm: useLlm });
    setSelected(r.diagnosis_key);
    setNotice({ text: t(`اتعمل ${r.proposed} اقتراح جديد.`, `${r.proposed} new suggestion(s).`), error: false });
  }, t("خلص الاقتراح.", "Suggestions ready."));

  const current = diagnoses.find(d => d.diagnosis_key === selected);
  const items = useMemo(() => (library?.items || []).filter(it =>
    filter === "all" || !it.quotes.some(q => q.status === "approved")), [library, filter]);
  const allCodes = useMemo(() => [...new Set(diagnoses.flatMap(d => d.case_codes))].sort(), [diagnoses]);

  return <div className="yd-admin-root yd-ref-root">
    <div className="yd-admin-head"><div><span className="ydash-kicker">EVALUATOR / REFERENCES</span>
      <h1>{t("مراجع التقييم", "Evaluator references")}</h1>
      <p>{t("الطالب بيشوف المراجع اللي اتوافق عليها هنا بس. كل مرجع سطور من الكتاب بالحرف.", "Students only see quotes approved here. Every quote is verbatim lines of a book.")}</p></div>
      <Link href="/dashboard/admin/cases" className="ydash-outline-action">{t("إدارة الحالات", "Case management")}</Link></div>
    {notice && <div role={notice.error ? "alert" : "status"} className={`yd-admin-notice ${notice.error ? "yd-admin-error" : "yd-admin-ok"}`}>{notice.text}</div>}

    <section className="yd-admin-import ydash-glass">
      <div><h2>{t("اقترح مراجع لحالة", "Suggest references for a case")}</h2>
        <p>{t("البحث بيجيب أقرب فقرات، والموديل بيختار السطور. كله بيتحفظ مقترح لحد ما تراجعه.", "Search finds passages and the model picks lines; everything stays proposed until reviewed.")}</p></div>
      <select value={caseCode} onChange={e => setCaseCode(e.target.value)} aria-label={t("كود الحالة", "Case code")}>
        <option value="">{t("اختار حالة", "Choose a case")}</option>{allCodes.map(c => <option key={c} value={c}>{c}</option>)}
      </select>
      <label className="yd-admin-check"><input type="checkbox" checked={useLlm} onChange={e => setUseLlm(e.target.checked)} />{t("الموديل يختار السطور", "Let the model pick lines")}</label>
      <button disabled={busy || !caseCode} onClick={propose}>{busy ? t("جاري…", "Working…") : t("اقترح", "Suggest")}</button>
    </section>

    <div className="yd-admin-toolbar">
      <label>{t("التشخيص", "Diagnosis")}
        <select value={selected} onChange={e => { setSelected(e.target.value); setPicker(null); }}>
          {diagnoses.map(d => <option key={d.diagnosis_key} value={d.diagnosis_key}>{d.diagnosis_key === "*" ? t("عام لكل التشخيصات", "All diagnoses (generic)") : d.label}</option>)}
        </select></label>
      {current && <span className="yd-ref-counts">{(["approved", "proposed", "stale", "rejected"] as Status[]).map(s =>
        <span key={s} className={`yd-admin-pill yd-ref-pill-${s}`}>{t(...STATUS_TEXT[s])}: {current.counts[s] || 0}</span>)}
        {current.case_codes.length > 0 && <small>{t("الحالات", "Cases")}: {current.case_codes.join("، ")}</small>}</span>}
      <label>{t("عرض", "Show")}
        <select value={filter} onChange={e => setFilter(e.target.value as "all" | "todo")}>
          <option value="all">{t("كل البنود", "All items")}</option><option value="todo">{t("البنود اللي لسه ملهاش مرجع متوافق عليه", "Items without an approved quote")}</option>
        </select></label>
    </div>

    <div className="yd-ref-items">{items.map(it => {
      const approved = it.quotes.some(q => q.status === "approved");
      return <section key={it.item_key} className="yd-ref-item ydash-glass">
        <div className="yd-admin-detail-head"><div>
          <h2>{locale === "ar" && it.item_label_ar ? it.item_label_ar : it.item_label}</h2>
          <small dir="ltr">{it.item_label} · {it.item_key}</small></div>
          <strong className={`yd-admin-pill ${approved ? "yd-ref-pill-approved" : "yd-ref-pill-none"}`}>
            {approved ? t("الطالب هيشوف المرجع", "Students see a reference") : t("الطالب مش هيشوف مرجع", "Students see no reference")}</strong></div>
        {it.quotes.length === 0 && <p className="yd-ref-meta">{t("مفيش اقتراح للبند ده. لو لقيت فقرة مناسبة في الكتاب اختارها.", "No suggestion for this item. Pick a passage if the books have one.")}</p>}
        {it.quotes.map(q => <QuoteCard key={`${q.id}:${q.status}:${q.lines.length}`} quote={q} busy={busy} t={t} onReview={review}
          onReplace={quote => setPicker({ item: it.item_key, start: quote.chunk_id, replaces: quote.id })} />)}
        {it.quotes.length === 0 && <button className="yd-ref-secondary" onClick={() => setPicker({ item: it.item_key, start: null, replaces: null })}>{t("اختار فقرة من الكتاب", "Pick a passage")}</button>}
        {picker?.item === it.item_key && <PassagePicker key={`${picker.item}:${picker.start}`} start={picker.start} diagnosisKey={selected} itemKey={it.item_key}
          replaces={picker.replaces} busy={busy} t={t} onPick={pick} onClose={() => setPicker(null)} />}
      </section>;
    })}</div>
  </div>;
}
