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
type AutoReview = { approved: number; rejected: number; left_for_a_person: number } | { error: string };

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

const STATUS_TEXT: Record<Status, [string, string]> = {
  proposed: ["مستني رأيك", "Waiting for you"],
  approved: ["✓ متوافق عليه", "✓ Approved"],
  rejected: ["مرفوض", "Rejected"],
  stale: ["محتاج نظرة تانية", "Needs another look"],
};

function LinePicker({ lines, picked, onToggle, name }: {
  lines: string[]; picked: boolean[]; onToggle: (i: number) => void; name: string;
}) {
  return <ol className="yd-ref-lines">{lines.map((ln, i) => <li key={`${name}-${i}`}>
    <label><input type="checkbox" checked={picked[i] ?? false} onChange={() => onToggle(i)} aria-label={`Line ${i + 1}`} />
      <span dir="ltr">{ln}</span></label>
  </li>)}</ol>;
}

const SOURCE_NAMES: Record<string, string> = {
  "clinical-cases-paediatrics": "Clinical Cases in Paediatrics",
  "who-imci-chart-booklet": "WHO IMCI",
  "who-pocket-book-hospital-care-children": "WHO Pocket Book",
};

function Agreement({ sources, t }: { sources: string[]; t: (ar: string, en: string) => string }) {
  const unique = [...new Set(sources)];
  if (unique.length === 0) return null;
  const strong = unique.length >= 2;
  const names = unique.map(s => SOURCE_NAMES[s] || s).join(" + ");
  return <span className={`yd-ref-agree ${strong ? "yd-ref-agree-strong" : ""}`}>
    {strong ? t(`قوي: ${unique.length} مصادر متفقة`, `Strong: ${unique.length} sources agree`) : t("مصدر واحد", "Single source")}
    {strong && <bdi dir="ltr"> ({names})</bdi>}
  </span>;
}

function Where({ q, t }: { q: { source_title: string; chapter: string | null; page_start: number | null; page_end: number | null }; t: (ar: string, en: string) => string }) {
  const page = q.page_start == null ? "" : q.page_end == null || q.page_end === q.page_start
    ? t(`صفحة ${q.page_start}`, `page ${q.page_start}`) : t(`صفحة ${q.page_start}–${q.page_end}`, `pages ${q.page_start}–${q.page_end}`);
  return <><bdi dir="ltr">{[q.source_title, q.chapter].filter(Boolean).join(" · ")}</bdi>{page && <> · <bdi>{page}</bdi></>}</>;
}

function QuoteCard({ quote, itemName, busy, onReview, onReplace, t }: {
  quote: Quote; itemName: string; busy: boolean; t: (ar: string, en: string) => string;
  onReview: (q: Quote, action: "approve" | "reject" | "reopen", lines?: string[], generic?: boolean) => void;
  onReplace: (q: Quote) => void;
}) {
  const [picked, setPicked] = useState<boolean[]>(() => quote.lines.map(() => true));
  const [editing, setEditing] = useState(false);
  const [generic, setGeneric] = useState(quote.generic);
  const chosen = quote.lines.filter((_, i) => picked[i]);
  const open = quote.status === "proposed" || quote.status === "stale";
  const auto = (quote.reviewer_name || "").startsWith("AI reviewer");
  const autoMatch = /([01](?:\.\d+)?)\)$/.exec(quote.reviewer_name || "");
  const autoConfidence = auto && autoMatch ? `${Math.round(parseFloat(autoMatch[1]) * 100)}%` : "";
  const unsure = open && (quote.note || "").startsWith("AI reviewer unsure");
  return <article className={`yd-ref-quote yd-ref-${quote.status}`}>
    <header>
      <strong className={`yd-admin-pill yd-ref-pill-${quote.status}`}>{t(...STATUS_TEXT[quote.status])}</strong>
      {quote.status !== "rejected" && <Agreement sources={quote.agreeing_sources ?? []} t={t} />}
      {quote.generic && <em>{t("نفس المرجع لكل الأمراض", "Same quote for every diagnosis")}</em>}
    </header>
    {open && <p className="yd-ref-question">{t(`هل الكلام ده مرجع مناسب لـ «${itemName}»؟`, `Is this a good reference for “${itemName}”?`)}</p>}
    {unsure && <p className="yd-ref-meta">{t("الذكاء الاصطناعي مش متأكد من ده، عشان كده مستني رأيك:", "The AI reviewer was not sure, so it waits for you:")} <bdi dir="ltr">{(quote.note || "").replace(/^AI reviewer unsure \([^)]*\):\s*/, "")}</bdi></p>}
    {quote.status === "stale" && <p className="yd-ref-meta">{t("الكتاب اتحدّث والسطور دي اتغيرت، فمحتاجة نظرة تانية.", "The book was updated and these lines changed, so they need another look.")}</p>}
    {editing
      ? <LinePicker name={quote.id} lines={quote.lines} picked={picked} onToggle={i => setPicked(p => p.map((v, j) => (j === i ? !v : v)))} />
      : <blockquote className="yd-ref-text" dir="ltr">{quote.lines.map((ln, i) => <span key={`${quote.id}-${i}`}>{ln}</span>)}</blockquote>}
    <p className="yd-ref-source"><Where q={quote} t={t} /></p>
    {open && <div className="yd-ref-actions">
      <button className="yd-ref-yes" disabled={busy || chosen.length === 0} onClick={() => onReview(quote, "approve", chosen, generic)}>
        {chosen.length === quote.lines.length ? t("✓ أيوه، مناسب", "✓ Yes, good") : t(`✓ مناسب (${chosen.length} سطر بس)`, `✓ Good (only ${chosen.length} line(s))`)}
      </button>
      <button className="yd-ref-no" disabled={busy} onClick={() => onReview(quote, "reject")}>{t("✕ لأ، مش مناسب", "✕ No, not right")}</button>
      <button className="yd-ref-secondary" disabled={busy} onClick={() => onReplace(quote)}>{t("أختار كلام تاني من الكتاب", "Choose other text from the books")}</button>
    </div>}
    {open && <details className="yd-ref-more">
      <summary>{t("خيارات أكتر", "More options")}</summary>
      <label className="yd-admin-check"><input type="checkbox" checked={editing} onChange={e => setEditing(e.target.checked)} />
        {t("أختار سطور معينة بس من الكلام ده", "Keep only some of these lines")}</label>
      <label className="yd-admin-check"><input type="checkbox" checked={generic} onChange={e => setGeneric(e.target.checked)} />
        {t("استخدم نفس المرجع للبند ده في كل الأمراض (زي الحرارة والحساسية)", "Use this quote for this item in every diagnosis (e.g. temperature, allergies)")}</label>
      <p className="yd-ref-meta">{t("اقترحه", "Suggested by")}: {quote.proposed_by}{quote.note ? ` · ${quote.note}` : ""}</p>
    </details>}
    {!open && <div className="yd-ref-actions">
      {quote.reviewer_name && (auto
        ? <span className="yd-ref-meta"><strong className="yd-ref-auto">{t("اتراجع أوتوماتيك", "Reviewed automatically")}</strong>{autoConfidence ? ` · ${t("ثقة", "confidence")} ${autoConfidence}` : ""}{quote.note ? ` · ${quote.note}` : ""}</span>
        : <span className="yd-ref-meta">{t("راجعه", "Reviewed by")} {quote.reviewer_name}</span>)}
      <button className="yd-ref-link" disabled={busy} onClick={() => onReview(quote, "reopen")}>{t("غيّرت رأيي، رجّعه للمراجعة", "Changed my mind: review again")}</button>
    </div>}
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
  const [searched, setSearched] = useState(false);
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
    setChunk(null); setSearched(false);
    try { setResults(await request<Chunk[]>(`/search?q=${encodeURIComponent(query)}&diagnosis_key=${encodeURIComponent(diagnosisKey)}`)); setSearched(true); }
    catch (e) { setError(e instanceof Error ? e.message : "Search failed"); }
  }
  const chosen = chunk ? chunk.lines.filter((_, i) => picked[i]) : [];
  return <section className="yd-ref-picker ydash-glass" aria-label={t("اختيار فقرة", "Pick a passage")}>
    <div className="yd-admin-detail-head"><h3>{t("دوّر في الكتب واختار السطور المناسبة", "Search the books and tick the right lines")}</h3><button onClick={onClose}>{t("قفل", "Close")}</button></div>
    <div className="yd-ref-search">
      <input dir="ltr" value={query} placeholder={t("اكتب كلمة بالإنجليزي، مثلاً: oxygen saturation", "Type a word, e.g. oxygen saturation")} onChange={e => setQuery(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter" && query.trim().length > 1) void search(); }} />
      <button disabled={query.trim().length < 2} onClick={() => void search()}>{t("بحث", "Search")}</button>
    </div>
    {error && <div role="alert" className="yd-admin-notice yd-admin-error">{error}</div>}
    {searched && !chunk && results.length === 0 && <p className="yd-ref-meta">{t("مفيش نتايج. جرّب كلمة تانية.", "No results. Try another word.")}</p>}
    {!chunk && results.length > 0 && <p className="yd-ref-meta">{t(`${results.length} نتيجة. دوس على واحدة عشان تشوفها وتختار سطورها.`, `${results.length} results. Click one to open it and tick its lines.`)}</p>}
    {!chunk && results.length > 0 && <ul className="yd-ref-results">{results.map(r => <li key={r.chunk_id}>
      <button className="yd-ref-secondary" onClick={() => void open(r.chunk_id)}><Where q={r} t={t} /></button>
      <small dir="ltr">{r.lines.slice(0, 2).join(" ")}</small>
    </li>)}</ul>}
    {chunk && <div className="yd-ref-chunk">
      {results.length > 0 && <button className="yd-ref-link" onClick={() => setChunk(null)}>{t("← رجوع لنتايج البحث", "← Back to search results")}</button>}
      <div className="yd-ref-chunk-head">
        <button className="yd-ref-secondary" disabled={!chunk.previous_chunk_id} onClick={() => chunk.previous_chunk_id && void open(chunk.previous_chunk_id)}>{t("الجزء اللي قبله", "Previous part")}</button>
        <span><Where q={chunk} t={t} /></span>
        <button className="yd-ref-secondary" disabled={!chunk.next_chunk_id} onClick={() => chunk.next_chunk_id && void open(chunk.next_chunk_id)}>{t("الجزء اللي بعده", "Next part")}</button>
      </div>
      <LinePicker name={chunk.chunk_id} lines={chunk.lines} picked={picked} onToggle={i => setPicked(p => p.map((v, j) => (j === i ? !v : v)))} />
      <button disabled={busy || chosen.length === 0}
        onClick={() => onPick({ diagnosis_key: diagnosisKey, item_key: itemKey, chunk_id: chunk.chunk_id, lines: chosen, replaces })}>
        {chosen.length === 0 ? t("علّم على السطور المناسبة الأول", "Tick the right lines first") : t(`✓ استخدم السطور دي (${chosen.length})`, `✓ Use these lines (${chosen.length})`)}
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
  const [filter, setFilter] = useState<"all" | "todo">("todo");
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
    const r = await request<{ diagnosis_key: string; proposed: number; auto_review: AutoReview | null }>("/propose", "POST", { case_code: caseCode.trim(), use_llm: useLlm });
    setSelected(r.diagnosis_key);
    const ar = r.auto_review;
    const reviewText = !ar ? "" : "error" in ar
      ? t(` المراجعة الأوتوماتيك موقفة: ${ar.error}`, ` Automatic review failed: ${ar.error}`)
      : t(` المراجعة الأوتوماتيك: ${ar.approved} اتوافق، ${ar.rejected} اترفض، ${ar.left_for_a_person} مستني رأيك.`,
        ` Automatic review: ${ar.approved} approved, ${ar.rejected} rejected, ${ar.left_for_a_person} left for you.`);
    setNotice({ text: t(`اتعمل ${r.proposed} اقتراح جديد.`, `${r.proposed} new suggestion(s).`) + reviewText, error: !!ar && "error" in ar });
  }, t("خلص الاقتراح.", "Suggestions ready."));

  const current = diagnoses.find(d => d.diagnosis_key === selected);
  const items = useMemo(() => (library?.items || []).filter(it =>
    filter === "all" || !it.quotes.some(q => q.status === "approved")), [library, filter]);
  const allCodes = useMemo(() => [...new Set(diagnoses.flatMap(d => d.case_codes))].sort(), [diagnoses]);

  const allItems = library?.items || [];
  const done = allItems.filter(it => it.quotes.some(q => q.status === "approved") || (it.quotes.length > 0 && it.quotes.every(q => q.status === "rejected"))).length;
  const name = (it: Item) => (locale === "ar" && it.item_label_ar ? it.item_label_ar : it.item_label);

  return <div className="yd-admin-root yd-ref-root">
    <div className="yd-admin-head"><div><span className="ydash-kicker">EVALUATOR / REFERENCES</span>
      <h1>{t("مراجعة مراجع التقييم", "Review evaluator references")}</h1>
      <p>{t("بعد كل محاكاة الطالب بيشوف تحت كل بند جملة من كتاب طبي كمرجع. هنا بتقول الجملة دي مناسبة ولا لأ. الطالب مش هيشوف غير اللي إنت وافقت عليه.",
        "After each simulation students see a sentence from a medical book under each item. Here you say whether it fits. Students only see what you approve.")}</p></div>
      <Link href="/dashboard/admin/cases" className="ydash-outline-action">{t("إدارة الحالات", "Case management")}</Link></div>
    {notice && <div role={notice.error ? "alert" : "status"} className={`yd-admin-notice ${notice.error ? "yd-admin-error" : "yd-admin-ok"}`}>{notice.text}</div>}

    <div className="yd-admin-toolbar">
      <label>{t("المرض", "Diagnosis")}
        <select value={selected} onChange={e => { setSelected(e.target.value); setPicker(null); }}>
          {diagnoses.map(d => <option key={d.diagnosis_key} value={d.diagnosis_key}>{d.diagnosis_key === "*" ? t("بنود عامة لكل الأمراض", "Items shared by all diagnoses") : d.label}</option>)}
        </select></label>
      <label>{t("عرض", "Show")}
        <select value={filter} onChange={e => setFilter(e.target.value as "all" | "todo")}>
          <option value="todo">{t("اللي محتاج رأيي بس", "Only what needs me")}</option><option value="all">{t("كل البنود", "All items")}</option>
        </select></label>
    </div>

    {library && allItems.length > 0 && <div className="yd-ref-progress ydash-glass" role="status">
      <strong>{done === allItems.length ? t("✓ خلصت مراجعة المرض ده", "✓ This diagnosis is fully reviewed") : t(`راجعت ${done} من ${allItems.length} بند`, `${done} of ${allItems.length} items reviewed`)}</strong>
      <progress max={allItems.length} value={done} />
      {current && current.case_codes.length > 0 && <small>{t("الحالات اللي بتستخدمه", "Cases using it")}: {current.case_codes.join("، ")}</small>}
    </div>}
    {library && items.length === 0 && allItems.length > 0 && <p className="yd-ref-empty">{t("مفيش حاجة مستنياك هنا. اختار «كل البنود» لو عايز تشوف اللي اتراجع.", "Nothing is waiting for you here. Choose “All items” to see what was reviewed.")}</p>}

    <div className="yd-ref-items">{items.map(it => {
      const approved = it.quotes.some(q => q.status === "approved");
      const visible = filter === "todo" ? it.quotes.filter(q => q.status === "proposed" || q.status === "stale") : it.quotes;
      return <section key={it.item_key} className="yd-ref-item ydash-glass">
        <div className="yd-admin-detail-head"><div>
          <h2>{name(it)}</h2>
          {locale === "ar" && it.item_label_ar && <small dir="ltr">{it.item_label}</small>}</div>
          <strong className={`yd-admin-pill ${approved ? "yd-ref-pill-approved" : "yd-ref-pill-none"}`}>
            {approved ? t("الطالب بيشوف مرجع", "Students see a reference") : t("الطالب مش بيشوف مرجع لسه", "Students see no reference yet")}</strong></div>
        {it.quotes.length === 0 && <p className="yd-ref-meta">{t("مفيش اقتراح للبند ده. لو تعرف كلام مناسب في الكتب اختاره، ولو مفيش سيبه: الطالب هيشوف البند من غير مرجع.", "No suggestion for this item. Choose text from the books if you know one; otherwise leave it and students see no reference.")}</p>}
        {visible.map(q => <QuoteCard key={`${q.id}:${q.status}:${q.lines.length}`} quote={q} itemName={name(it)} busy={busy} t={t} onReview={review}
          onReplace={quote => setPicker({ item: it.item_key, start: quote.chunk_id, replaces: quote.id })} />)}
        {(it.quotes.length === 0 || (!approved && it.quotes.every(q => q.status === "rejected"))) &&
          <button className="yd-ref-secondary" onClick={() => setPicker({ item: it.item_key, start: null, replaces: null })}>{t("أختار كلام من الكتب", "Choose text from the books")}</button>}
        {picker?.item === it.item_key && <PassagePicker key={`${picker.item}:${picker.start}`} start={picker.start} diagnosisKey={selected} itemKey={it.item_key}
          replaces={picker.replaces} busy={busy} t={t} onPick={pick} onClose={() => setPicker(null)} />}
      </section>;
    })}</div>

    <details className="yd-ref-admin ydash-glass">
      <summary>{t("للأدمن: اعمل اقتراحات لحالة جديدة", "Admin: make suggestions for a new case")}</summary>
      <p>{t("بيدوّر في الكتب ويقترح جملة لكل بند في الحالة. الاقتراحات بتفضل مستنية المراجعة، والطالب مش بيشوفها.", "Searches the books and suggests a quote for each item of the case. Suggestions wait for review; students do not see them.")}</p>
      <div className="yd-ref-actions">
        <select value={caseCode} onChange={e => setCaseCode(e.target.value)} aria-label={t("الحالة", "Case")}>
          <option value="">{t("اختار حالة", "Choose a case")}</option>{allCodes.map(c => <option key={c} value={c}>{c}</option>)}
        </select>
        <label className="yd-admin-check"><input type="checkbox" checked={useLlm} onChange={e => setUseLlm(e.target.checked)} />{t("خلي الذكاء الاصطناعي يختار السطور بدقة", "Let AI pick the exact lines")}</label>
        <button disabled={busy || !caseCode} onClick={propose}>{busy ? t("جاري…", "Working…") : t("اقترح", "Suggest")}</button>
      </div>
    </details>
  </div>;
}
