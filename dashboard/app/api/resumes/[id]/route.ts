// Server-side route that serves a generated resume PDF by jb_generated_resumes.id.
// Always reads pdf_bytes (BYTEA) from the DB — no local file dependency.
//
// We use the SERVICE_ROLE key here (NOT the anon key) so we can read pdf_bytes
// even when RLS is enabled. Put it in dashboard/.env.local as
//   SUPABASE_SERVICE_ROLE_KEY=...
// (never expose this to the browser — only used in the API route).

import { NextRequest, NextResponse } from "next/server";
import { createClient } from "@supabase/supabase-js";

export const dynamic = "force-dynamic";

function admin() {
  const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
  // Fall back to anon key if no service-role key is provided — works fine
  // when RLS isn't in the way of pdf_bytes.
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY
            ?? process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  if (!url || !key) throw new Error("Supabase URL/key missing");
  return createClient(url, key, { auth: { persistSession: false } });
}

export async function GET(_req: NextRequest, ctx: { params: { id: string } }) {
  const id = parseInt(ctx.params.id, 10);
  if (!isFinite(id)) {
    return new NextResponse("Invalid resume id", { status: 400 });
  }

  let row: { pdf_bytes: string | Buffer | null } | null = null;
  try {
    const sb = admin();
    const { data, error } = await sb
      .from("jb_generated_resumes")
      .select("pdf_bytes")
      .eq("id", id)
      .maybeSingle();
    if (error) throw error;
    row = data as any;
  } catch (e) {
    return new NextResponse("DB error: " + (e as Error).message, { status: 500 });
  }

  if (!row) return new NextResponse("Resume not found", { status: 404 });

  if (row.pdf_bytes) {
    // Supabase returns BYTEA as a base64 string. Convert.
    let buf: Buffer;
    if (typeof row.pdf_bytes === "string") {
      // postgrest hex/base64 — try base64 first, then hex
      const s = row.pdf_bytes as unknown as string;
      if (s.startsWith("\\x")) {
        buf = Buffer.from(s.slice(2), "hex");
      } else {
        buf = Buffer.from(s, "base64");
      }
    } else {
      buf = Buffer.from(row.pdf_bytes as any);
    }
    const blob = new Blob([new Uint8Array(buf)], { type: "application/pdf" });
    return new NextResponse(blob, {
      status: 200,
      headers: {
        "Content-Type":  "application/pdf",
        "Cache-Control": "no-store",
        "Content-Disposition": `inline; filename="resume_${id}.pdf"`,
      },
    });
  }

  return new NextResponse("Resume has no PDF on disk or in DB", { status: 404 });
}
