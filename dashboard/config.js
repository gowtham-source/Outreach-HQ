// dashboard/config.js  —  edit this with YOUR Supabase URL + anon key
//
// The anon key is safe to expose because Postgres Row Level Security (RLS)
// controls what it can actually read. If you haven't enabled RLS yet, this
// dashboard works fine on localhost but should NOT be shipped publicly until
// you do.
//
// Get your URL + anon key from:
//   https://supabase.com/dashboard/project/<your-project>/settings/api

window.PJ_CONFIG = {
    SUPABASE_URL:  "https://YOUR-PROJECT.supabase.co",
    SUPABASE_ANON_KEY: "YOUR_ANON_KEY_HERE",

    // Local resume PDF download base. The Python service writes PDFs to
    // ./resumes/, served by `dashboard/server.py` if you run it.
    RESUME_BASE: "http://localhost:8765/resumes",

    // Misc
    DASHBOARD_TITLE: "Project-Job · Dashboard",
    BRAND_ACCENT: "#a78bfa",   // tailwind violet-400
};
