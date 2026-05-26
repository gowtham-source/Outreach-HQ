// dashboard/common.js  —  shared utilities + Supabase client

// Initialize Supabase client (loaded from CDN in HTML)
const sb = window.supabase.createClient(
    window.PJ_CONFIG.SUPABASE_URL,
    window.PJ_CONFIG.SUPABASE_ANON_KEY,
);
window.sb = sb;

// ─── formatting helpers ────────────────────────────────────────────
window.fmt = {
    money: (v) => `$${Number(v || 0).toFixed(4)}`,
    int:   (v) => new Intl.NumberFormat().format(Number(v || 0)),
    short: (v, n = 60) => (v ? String(v).slice(0, n) + (String(v).length > n ? "…" : "") : ""),
    relTime(ts) {
        if (!ts) return "—";
        const ms = Date.now() - new Date(ts).getTime();
        const s = Math.floor(ms / 1000);
        if (s < 60)        return `${s}s ago`;
        if (s < 3600)      return `${Math.floor(s / 60)}m ago`;
        if (s < 86400)     return `${Math.floor(s / 3600)}h ago`;
        if (s < 86400 * 7) return `${Math.floor(s / 86400)}d ago`;
        return new Date(ts).toLocaleDateString();
    },
    tierClass(tier) {
        return {
            "S":    "bg-fuchsia-500/20 text-fuchsia-300 ring-fuchsia-400/40",
            "A":    "bg-violet-500/20 text-violet-300 ring-violet-400/40",
            "B":    "bg-sky-500/20 text-sky-300 ring-sky-400/40",
            "C":    "bg-slate-500/20 text-slate-300 ring-slate-400/40",
            "Skip": "bg-zinc-700/30 text-zinc-400 ring-zinc-600/40",
        }[tier] || "bg-zinc-700/30 text-zinc-400 ring-zinc-600/40";
    },
    statusClass(status) {
        return {
            "ready":         "bg-emerald-500/20 text-emerald-300 ring-emerald-400/40",
            "applied":       "bg-emerald-500/20 text-emerald-300 ring-emerald-400/40",
            "pending":       "bg-amber-500/20 text-amber-300 ring-amber-400/40",
            "generating":    "bg-amber-500/20 text-amber-300 ring-amber-400/40 animate-pulse",
            "failed":        "bg-rose-500/20 text-rose-300 ring-rose-400/40",
            "rejected":      "bg-rose-500/20 text-rose-300 ring-rose-400/40",
            "ghosted":       "bg-zinc-700/30 text-zinc-400 ring-zinc-600/40",
            "needs_manual":  "bg-violet-500/20 text-violet-300 ring-violet-400/40",
            "skipped":       "bg-zinc-700/30 text-zinc-400 ring-zinc-600/40",
            "interview":     "bg-cyan-500/20 text-cyan-300 ring-cyan-400/40",
            "offer":         "bg-fuchsia-500/20 text-fuchsia-300 ring-fuchsia-400/40",
        }[status] || "bg-zinc-700/30 text-zinc-400 ring-zinc-600/40";
    },
};

// ─── sidebar ───────────────────────────────────────────────────────
window.renderSidebar = function(activePage) {
    const items = [
        { id: "overview",      label: "Overview",      icon: "📊", href: "index.html" },
        { id: "applications",  label: "Applications",  icon: "🎯", href: "applications.html" },
        { id: "outreach",      label: "Outreach",      icon: "✉️",  href: "outreach.html" },
        { id: "linkedin",      label: "LinkedIn Notes",icon: "💬", href: "linkedin.html" },
        { id: "costs",         label: "Token Costs",   icon: "💰", href: "costs.html" },
    ];
    return `
      <aside class="w-60 shrink-0 h-screen sticky top-0 border-r border-white/5 bg-zinc-950/80 backdrop-blur flex flex-col">
        <div class="px-6 py-6 border-b border-white/5">
          <div class="text-lg font-semibold tracking-tight bg-gradient-to-r from-fuchsia-300 to-violet-300 bg-clip-text text-transparent">Project-Job</div>
          <div class="text-[11px] text-zinc-500 mt-0.5">Personal CRM</div>
        </div>
        <nav class="flex-1 py-4 px-2 space-y-0.5">
          ${items.map(item => `
            <a href="${item.href}"
               class="flex items-center gap-3 px-4 py-2.5 rounded-lg text-sm transition
                      ${activePage === item.id
                        ? 'bg-white/5 text-white ring-1 ring-white/10'
                        : 'text-zinc-400 hover:text-white hover:bg-white/5'}">
              <span class="text-base">${item.icon}</span>
              <span>${item.label}</span>
            </a>
          `).join("")}
        </nav>
        <div class="p-4 border-t border-white/5 text-[10px] text-zinc-500">
          <div>Reads directly from Supabase Postgres.</div>
          <div class="mt-1">Service writes · Frontend reads.</div>
        </div>
      </aside>
    `;
};

// ─── stat card primitive ───────────────────────────────────────────
window.statCard = function({ label, value, delta, accent = "violet" }) {
    const grad = {
        violet:  "from-violet-500/10  to-fuchsia-500/5  ring-violet-400/20",
        emerald: "from-emerald-500/10 to-cyan-500/5    ring-emerald-400/20",
        amber:   "from-amber-500/10   to-orange-500/5  ring-amber-400/20",
        rose:    "from-rose-500/10    to-fuchsia-500/5 ring-rose-400/20",
        sky:     "from-sky-500/10     to-blue-500/5    ring-sky-400/20",
    }[accent] || "from-violet-500/10 to-fuchsia-500/5 ring-violet-400/20";
    return `
      <div class="rounded-2xl p-5 bg-gradient-to-br ${grad} ring-1 backdrop-blur">
        <div class="text-xs text-zinc-400 uppercase tracking-wider">${label}</div>
        <div class="mt-2 text-3xl font-semibold text-white">${value}</div>
        ${delta ? `<div class="mt-1 text-xs text-zinc-400">${delta}</div>` : ""}
      </div>
    `;
};

// ─── toast ──────────────────────────────────────────────────────────
window.toast = function(msg, kind = "info") {
    const wrap = document.getElementById("toast-stack") || (() => {
        const el = document.createElement("div");
        el.id = "toast-stack";
        el.className = "fixed bottom-6 right-6 z-50 flex flex-col gap-2";
        document.body.appendChild(el);
        return el;
    })();
    const colors = {
        info:  "bg-zinc-800 ring-white/10 text-zinc-100",
        ok:    "bg-emerald-600/90 ring-emerald-400/30 text-white",
        err:   "bg-rose-600/90    ring-rose-400/30    text-white",
        warn:  "bg-amber-600/90   ring-amber-400/30   text-white",
    };
    const el = document.createElement("div");
    el.className = `rounded-lg px-4 py-2.5 text-sm ring-1 ${colors[kind] || colors.info} shadow-lg animate-in fade-in slide-in-from-bottom-3`;
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 3500);
};

// ─── copy-to-clipboard ──────────────────────────────────────────────
window.copyToClipboard = async function(text) {
    try {
        await navigator.clipboard.writeText(text);
        window.toast("Copied", "ok");
    } catch (e) {
        window.toast("Copy failed: " + e.message, "err");
    }
};

// ─── Sane default theme ────────────────────────────────────────────
tailwind.config = {
    theme: {
        extend: {
            fontFamily: {
                sans: ['"Inter"', '"Segoe UI"', "sans-serif"],
            },
            animation: {
                "fade-in": "fadeIn 0.3s ease-out",
            },
        }
    }
};
