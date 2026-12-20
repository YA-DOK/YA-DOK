import { connection } from "next/server";
import Link from "next/link";
import { createClient } from "@/lib/supabase/server";
import { AdminReferences } from "@/components/dashboard/admin-references";
import "@/components/dashboard/admin-cases.css";
import "@/components/dashboard/admin-references.css";

export const instant = false;
const apiBase = process.env.API_INTERNAL_URL || process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default async function AdminReferencesPage() {
  await connection();
  const supabase = await createClient();
  const { data: { user }, error } = await supabase.auth.getUser();
  if (error || !user) return <div className="yd-admin-message">Please sign in.</div>;
  const { data: { session } } = await supabase.auth.getSession();
  const token = session?.access_token;
  if (!token) return <div className="yd-admin-message">Session expired. Please sign in again.</div>;
  let allowed = false;
  try {
    const response = await fetch(new URL("/api/v1/admin/references/diagnoses", apiBase), {
      cache: "no-store", headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(8000),
    });
    allowed = response.ok;
  } catch { /* Fail closed, like the other admin pages. */ }
  if (!allowed) return <div className="yd-admin-message"><h1>Admin access required</h1><p>Only doctors and administrators can review evaluator references. Check that FastAPI is running.</p><Link href="/dashboard">Back to dashboard</Link></div>;
  return <AdminReferences />;
}
