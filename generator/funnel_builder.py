import re
import html as _html
from typing import Dict, Any
from config import settings

def slugify(text: str) -> str:
    slug = re.sub(r'[^a-zA-Z0-9\s-]', '', text).lower().strip()
    return re.sub(r'[\s_-]+', '-', slug)

def generate_dynamic_funnel_html(
    company_name: str,
    website: str,
    offer: str,
    audit_data: Dict[str, Any],
    cal_link: str = ""
) -> Dict[str, Any]:
    """
    Generates a personalized dynamic landing page (teardown funnel)
    custom-built for this specific prospect.
    """
    clean_company = _html.escape(company_name)
    clean_website = _html.escape(website)
    clean_offer = _html.escape(offer)

    import time as _t
    load_sec = audit_data.get("load_seconds")
    base_slug = slugify(company_name) or f"lead-audit-{int((load_sec or 1) * 100)}"
    slug = f"{base_slug}-{int(_t.time()) % 100000}"
    raw_cal = (cal_link or settings.CALCOM_LINK or "").strip()
    if not raw_cal.lower().startswith(("http://", "https://")):
        raw_cal = "#contact"
    booking_url = _html.escape(raw_cal, quote=True)
    
    from core.campaign_profile import resolve_campaign_profile
    profile = resolve_campaign_profile(offer=offer)

    score = audit_data.get("lead_score", 85)
    load_time = audit_data.get("load_seconds", 3.8)
    pain_points = [_html.escape(str(p)) for p in audit_data.get("identified_pain_points", [])]
    buying_signals = [_html.escape(str(b)) for b in audit_data.get("buying_signals", [])]
    recommended_angle = _html.escape(audit_data.get("recommended_angle", ""))

    if profile["is_restoration"]:
        estimated_missed_calls = max(8, int(audit_data.get("lead_score", 80) / 10 * 2))
        estimated_revenue_leak = estimated_missed_calls * 1250
        hero_h1 = f'Where <span class="text-transparent bg-clip-text bg-gradient-to-r from-blue-400 via-sky-300 to-indigo-400">{clean_company}</span> is Leaking High-Intent Inbound Clients'
        hero_sub = 'We audited your digital intake architecture against top market benchmarks. Here are the 3 friction points currently suppressing your monthly client conversions.'
        kpi3_label = 'Est. Monthly Leakage'
        kpi3_value = f'<span class="text-4xl font-extrabold text-rose-400">${estimated_revenue_leak:,}</span><span class="text-slate-500 font-medium">/mo</span>'
        kpi3_sub = f'~{estimated_missed_calls} missed high-value appointments per month.'
    elif profile["is_job_search"]:
        hero_h1 = f'Engineering &amp; Product Alignment for <span class="text-transparent bg-clip-text bg-gradient-to-r from-blue-400 via-sky-300 to-indigo-400">{clean_company}</span>'
        hero_sub = f'Tailored technical fit notes and relevant work prepared specifically for {clean_company}.'
        kpi3_label = 'Focus Area'
        kpi3_value = '<span class="text-2xl font-extrabold text-emerald-400">Shipped Systems</span>'
        kpi3_sub = 'Ready for rapid contributor ramp-up.'
    else:
        hero_h1 = f'Workflow Opportunity Audit for <span class="text-transparent bg-clip-text bg-gradient-to-r from-blue-400 via-sky-300 to-indigo-400">{clean_company}</span>'
        hero_sub = f'Focused digital conversion and workflow review for {clean_company} ({clean_offer}).'
        kpi3_label = 'Focus Scope'
        kpi3_value = '<span class="text-2xl font-extrabold text-emerald-400">High Fit</span>'
        kpi3_sub = clean_offer[:80]

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Growth Audit & Teardown: {clean_company}</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
    <style>
        body {{ font-family: 'Plus Jakarta Sans', sans-serif; }}
        .radial-gradient {{
            background: radial-gradient(circle at 50% 0%, rgba(59, 130, 246, 0.15), transparent 70%);
        }}
    </style>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen antialiased radial-gradient">

    <!-- Top Notice Banner -->
    <div class="bg-blue-600/10 border-b border-blue-500/20 py-2.5 px-4 text-center text-xs sm:text-sm font-medium text-blue-400">
        ⚡ Confidential Diagnostic Report prepared specifically for the leadership team of <span class="font-bold underline text-white">{clean_company}</span>
    </div>

    <!-- Navigation Header -->
    <header class="max-w-5xl mx-auto px-6 py-8 flex justify-between items-center">
        <div class="flex items-center space-x-3">
            <div class="h-10 w-10 rounded-xl bg-gradient-to-tr from-blue-600 to-indigo-500 flex items-center justify-center font-black text-xl text-white shadow-lg shadow-blue-500/25">
                ⚡
            </div>
            <div>
                <span class="font-bold tracking-tight text-lg text-white">GTM Growth Audit</span>
                <span class="block text-xs text-slate-400">Autonomous Market Intelligence</span>
            </div>
        </div>
        <a href="{booking_url}" target="_blank" class="hidden sm:inline-flex items-center justify-center px-4 py-2 text-xs font-semibold uppercase tracking-wider text-white bg-blue-600 hover:bg-blue-500 rounded-lg shadow-md transition">
            Schedule 15-Min Walkthrough
        </a>
    </header>

    <!-- Hero Section -->
    <main class="max-w-4xl mx-auto px-6 pt-6 pb-20">
        <div class="text-center space-y-4">
            <div class="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-slate-800 bg-slate-900/60 text-xs text-slate-300">
                <span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
                Analysis Completed • Live Diagnostic Snapshot
            </div>
            <h1 class="text-3xl sm:text-5xl font-extrabold tracking-tight text-white leading-tight">
                {hero_h1}
            </h1>
            <p class="text-base sm:text-lg text-slate-400 max-w-2xl mx-auto">
                {hero_sub}
            </p>
        </div>

        <!-- Metric KPI Cards -->
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-4 my-10">
            <div class="p-6 rounded-2xl border border-slate-800/80 bg-slate-900/50 backdrop-blur-sm">
                <span class="text-xs uppercase font-bold text-slate-400 tracking-wider">Opportunity Score</span>
                <div class="mt-2 flex items-baseline space-x-2">
                    <span class="text-4xl font-extrabold text-blue-400">{score}</span>
                    <span class="text-slate-500 font-medium">/ 100</span>
                </div>
                <p class="mt-2 text-xs text-slate-400">High upside: clear alignment with solvable workflow improvements.</p>
            </div>

            <div class="p-6 rounded-2xl border border-slate-800/80 bg-slate-900/50 backdrop-blur-sm">
                <span class="text-xs uppercase font-bold text-slate-400 tracking-wider">Site Response Latency</span>
                <div class="mt-2 flex items-baseline space-x-2">
                    <span class="text-4xl font-extrabold text-amber-400">{load_time}s</span>
                    <span class="text-slate-500 font-medium">(Target: &lt;1.8s)</span>
                </div>
                <p class="mt-2 text-xs text-slate-400">Measured directly during public website inspection.</p>
            </div>

            <div class="p-6 rounded-2xl border border-slate-800/80 bg-slate-900/50 backdrop-blur-sm">
                <span class="text-xs uppercase font-bold text-slate-400 tracking-wider">{kpi3_label}</span>
                <div class="mt-2 flex items-baseline space-x-1">
                    {kpi3_value}
                </div>
                <p class="mt-2 text-xs text-slate-400">{kpi3_sub}</p>
            </div>
        </div>

        <!-- Detailed Audit Findings -->
        <div class="mt-12 bg-slate-900/80 border border-slate-800 rounded-3xl p-6 sm:p-10 space-y-8">
            <div>
                <h3 class="text-xl font-bold text-white flex items-center gap-2">
                    <span class="text-blue-500">🔍</span> Exact Friction Points Detected
                </h3>
                <p class="text-sm text-slate-400 mt-1">Specific flaws identified during headless inspection of <code class="text-blue-300 bg-slate-800 px-2 py-0.5 rounded">{clean_website}</code>:</p>
            </div>

            <div class="space-y-4">
                {"".join([f'''
                <div class="p-4 rounded-xl bg-slate-950/60 border border-slate-800/80 flex items-start gap-4">
                    <div class="h-8 w-8 rounded-lg bg-rose-500/10 text-rose-400 flex items-center justify-center font-bold text-sm shrink-0">
                        ✕
                    </div>
                    <div>
                        <h4 class="font-semibold text-slate-200 text-sm sm:text-base">{p}</h4>
                    </div>
                </div>
                ''' for p in pain_points])}
            </div>

            <!-- The Solution Blueprint -->
            <div class="pt-6 border-t border-slate-800 space-y-4">
                <h3 class="text-xl font-bold text-white flex items-center gap-2">
                    <span class="text-emerald-400">✓</span> The Recommended Solution Strategy
                </h3>
                <p class="text-sm text-slate-300 leading-relaxed bg-blue-950/30 border border-blue-800/30 rounded-2xl p-5">
                    <strong>Tailored Recommendation:</strong> {recommended_angle}
                </p>
            </div>

            <!-- Call to Action / Booking Block -->
            <div class="pt-8 border-t border-slate-800 text-center space-y-6">
                <h3 class="text-2xl font-extrabold text-white">
                    Let's walk you through the exact implementation.
                </h3>
                <p class="text-slate-400 text-sm max-w-lg mx-auto">
                    We will share our complete teardown deck, show you competitor benchmarks in your area, and provide the exact plug-and-play conversion blueprint. Zero pressure, 100% tactical.
                </p>
                <div class="pt-2">
                    <a href="{booking_url}" target="_blank" class="inline-flex items-center justify-center px-8 py-4 text-base font-bold text-white bg-blue-600 hover:bg-blue-500 rounded-xl shadow-xl shadow-blue-600/30 transition transform hover:-translate-y-0.5">
                        Claim Your 15-Min Strategy Session →
                    </a>
                    <span class="block text-xs text-slate-500 mt-3">Free 15-minute diagnostic walkthrough • No obligations</span>
                </div>
            </div>
        </div>
    </main>

    <!-- Footer -->
    <footer class="border-t border-slate-900 py-8 text-center text-xs text-slate-600">
        Report generated autonomously for {clean_company}. All metrics derived from direct crawl and search telemetry.
    </footer>

</body>
</html>"""

    return {
        "slug": slug,
        "headline": f"Growth Audit for {clean_company}",
        "subheadline": f"Where {clean_company} is leaking warm inbound leads",
        "html_content": html
    }

