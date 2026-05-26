"""Tiny static-file server for the dashboard.

Serves:
  /              → dashboard/index.html
  /<file>.html   → dashboard/<file>.html
  /resumes/<resume_id>.pdf  → resumes/resume_*.pdf (looked up in jb_generated_resumes)

The dashboard reads JSON data from Supabase directly via supabase-js. This
server's only job is to (a) host the HTML files and (b) translate
`/resumes/<id>.pdf` URLs to the actual file paths on disk (since those are
named with company + timestamp, not a stable id).

Usage:
  uv run python -m dashboard.server          # listens on :8765
  uv run python -m dashboard.server --port 8080
"""

from __future__ import annotations

import argparse
import logging
import mimetypes
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, unquote

# Make repo root importable so we can read jb_generated_resumes
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv
load_dotenv()
from src import db          # noqa: E402

logger = logging.getLogger("dashboard")

ROOT_DIR = Path(__file__).resolve().parent          # ./dashboard
RESUME_DIR = Path(__file__).resolve().parent.parent / "resumes"


# ─────────────────────────────────────────────────────────────────────
# Resume id → file path
# ─────────────────────────────────────────────────────────────────────

def resume_path_for(resume_id: int) -> Optional[Path]:
    """Look up the on-disk PDF path for a jb_generated_resumes row id."""
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pdf_path, pdf_bytes FROM jb_generated_resumes WHERE id = %s",
                (resume_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            disk_path = row[0]
            if disk_path:
                p = Path(disk_path)
                if p.exists():
                    return p
            # Fallback — if the row has pdf_bytes but no on-disk file, write it
            pdf_bytes = row[1]
            if pdf_bytes:
                RESUME_DIR.mkdir(parents=True, exist_ok=True)
                p = RESUME_DIR / f"_cached_{resume_id}.pdf"
                p.write_bytes(pdf_bytes)
                return p
            return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────
# HTTP handler
# ─────────────────────────────────────────────────────────────────────

class DashboardHandler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        logger.info("%s %s", self.address_string(), fmt % args)

    def end_headers(self):
        # Allow the page to call Supabase + Chart.js / Tailwind CDNs
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_GET(self):
        path = unquote(urlparse(self.path).path)

        if path == "/" or path == "":
            return self._serve_file(ROOT_DIR / "index.html", "text/html")

        # /resumes/<id>.pdf
        if path.startswith("/resumes/") and path.endswith(".pdf"):
            try:
                rid = int(path.rsplit("/", 1)[1].rsplit(".", 1)[0])
            except ValueError:
                return self._respond(404, b"bad resume id")
            p = resume_path_for(rid)
            if not p or not p.exists():
                return self._respond(404, b"resume not found")
            return self._serve_file(p, "application/pdf")

        # Static dashboard files
        rel = path.lstrip("/")
        local = (ROOT_DIR / rel).resolve()
        if not str(local).startswith(str(ROOT_DIR)):
            return self._respond(403, b"forbidden")
        if not local.exists() or not local.is_file():
            return self._respond(404, b"not found")

        ctype = mimetypes.guess_type(str(local))[0] or "application/octet-stream"
        return self._serve_file(local, ctype)

    # ── helpers ──────────────────────────────────────────────────
    def _serve_file(self, p: Path, ctype: str):
        try:
            data = p.read_bytes()
        except Exception as e:
            return self._respond(500, f"read error: {e}".encode())
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _respond(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


# ─────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────

def main() -> int:
    p = argparse.ArgumentParser(description="Project-Job dashboard static server")
    p.add_argument("--port", type=int, default=int(os.getenv("DASHBOARD_PORT", "8765")))
    p.add_argument("--host", default=os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%H:%M:%S",
    )

    srv = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print("─" * 60)
    print(f"  Dashboard: http://{args.host}:{args.port}/")
    print(f"  Resumes:   http://{args.host}:{args.port}/resumes/<id>.pdf")
    print(f"  Root dir:  {ROOT_DIR}")
    print(f"  PDF dir:   {RESUME_DIR}")
    print("─" * 60)
    print("  Don't forget to edit dashboard/config.js with your Supabase URL + anon key.")
    print("  Press Ctrl-C to stop.")
    print()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down…")
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
