import { connection } from "next/server";
import Link from "next/link";
import { createClient } from "@/lib/supabase/server";
import { CaseBuilderPanel } from "@/components/dashboard/case-builder-panel";
import "@/components/dashboard/admin-cases.css";
import "@/components/dashboard/case-builder.css";

export const instant = false;

export default async function CaseBuilderPage() {
  await connection();
  if (process.env.CASE_BUILDER_LOCAL_UI !== "1") {
    return <div className="yd-admin-message">Local Case Builder is disabled.</div>;
  }
  const supabase = await createClient();
  const { data: { user }, error } = await supabase.auth.getUser();
  if (error || !user) return <div className="yd-admin-message">Please sign in.</div>;
  const { data: { session } } = await supabase.auth.getSession();
  const token = session?.access_token;
  if (!token) return <div className="yd-admin-message">Session expired.</div>;
  const base = process.env.API_INTERNAL_URL || process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
  let allowed = false;
  try {
    const response = await fetch(new URL("/api/v1/admin/cases?limit=1", base), {
      cache: "no-store", headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(8000),
    });
    allowed = response.ok;
  } catch { /* Fail closed, like the existing admin page. */ }
  if (!allowed) return <div className="yd-admin-message"><h1>Admin access required</h1><p>Check your role and FastAPI connection.</p><Link href="/dashboard">Back to dashboard</Link></div>;
  return <CaseBuilderPanel />;
}
