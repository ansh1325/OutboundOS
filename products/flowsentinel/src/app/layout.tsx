import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: {
    default: "FlowSentinel — Silent Checkout, Lead-Form & Conversion-Flow Sentinel",
    template: "%s | FlowSentinel",
  },
  description:
    "Catch broken lead forms, dead booking widgets, expired SSL, and failing SPF/DMARC before ad spend leaks away. Live diagnostics in 20 seconds, zero engineering setup.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen flex flex-col bg-slate-50 text-slate-900 antialiased">
        <a href="#main-content" className="skip-link">
          Skip to main content
        </a>

        <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/95 backdrop-blur-sm">
          <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-3">
            <Link href="/" className="flex items-center gap-2 font-extrabold text-base sm:text-lg text-slate-900 tracking-tight shrink-0">
              <span className="h-8 w-8 rounded-lg bg-slate-900 text-white flex items-center justify-center text-sm font-black">
                FS
              </span>
              <span>FlowSentinel</span>
            </Link>

            <nav aria-label="Primary navigation" className="hidden md:flex items-center gap-6 text-sm font-semibold text-slate-700">
              <Link href="/#proof" className="hover:text-slate-950 transition">
                Live Check
              </Link>
              <Link href="/tools/contact-form-checker" className="hover:text-slate-950 transition">
                Tools
              </Link>
              <Link href="/compare/datadog-synthetics-alternative" className="hover:text-slate-950 transition">
                Compare
              </Link>
              <Link href="/for/saas-founders" className="hover:text-slate-950 transition">
                Use Cases
              </Link>
              <Link href="/integrations" className="hover:text-slate-950 transition">
                Integrations
              </Link>
              <Link href="/#pricing" className="hover:text-slate-950 transition">
                Pricing
              </Link>
            </nav>

            <div className="flex items-center gap-2 sm:gap-3 text-xs sm:text-sm shrink-0">
              <Link
                href="/login"
                className="px-3 py-2 rounded-lg font-semibold text-slate-700 hover:bg-slate-100 transition whitespace-nowrap"
              >
                Sign in
              </Link>
              <Link
                href="/dashboard"
                className="px-3.5 py-2 rounded-lg font-bold bg-slate-900 text-white hover:bg-slate-800 transition whitespace-nowrap"
              >
                Dashboard
              </Link>
            </div>
          </div>
          <nav aria-label="Mobile quick links" className="md:hidden border-t border-slate-100 px-4 py-2 flex items-center gap-4 overflow-x-auto text-xs font-semibold text-slate-700">
            <Link href="/#proof" className="whitespace-nowrap hover:text-slate-950">Live Check</Link>
            <Link href="/tools/contact-form-checker" className="whitespace-nowrap hover:text-slate-950">Tools</Link>
            <Link href="/compare/datadog-synthetics-alternative" className="whitespace-nowrap hover:text-slate-950">Compare</Link>
            <Link href="/for/saas-founders" className="whitespace-nowrap hover:text-slate-950">Use Cases</Link>
            <Link href="/integrations" className="whitespace-nowrap hover:text-slate-950">Integrations</Link>
            <Link href="/#pricing" className="whitespace-nowrap hover:text-slate-950">Pricing</Link>
          </nav>
        </header>

        <main id="main-content" className="flex-1">
          {children}
        </main>

        <footer className="border-t border-slate-200 bg-white mt-16">
          <div className="max-w-6xl mx-auto px-4 sm:px-6 py-10 grid grid-cols-1 md:grid-cols-4 gap-8 text-sm">
            <div className="space-y-2">
              <div className="font-extrabold text-slate-900">FlowSentinel</div>
              <p className="text-slate-600 leading-relaxed">
                Continuous conversion-flow monitoring for checkout buttons, lead forms, booking embeds, and domain email authentication.
              </p>
            </div>
            <div>
              <div className="font-bold text-slate-900 mb-2">Free Diagnostic Tools</div>
              <ul className="space-y-1.5 text-slate-700">
                <li><Link href="/tools/contact-form-checker" className="hover:underline">Contact Form Checker</Link></li>
                <li><Link href="/tools/shopify-checkout-health-check" className="hover:underline">Shopify Checkout Check</Link></li>
                <li><Link href="/tools/spf-dmarc-form-delivery-audit" className="hover:underline">SPF &amp; DMARC Audit</Link></li>
              </ul>
            </div>
            <div>
              <div className="font-bold text-slate-900 mb-2">Comparisons</div>
              <ul className="space-y-1.5 text-slate-700">
                <li><Link href="/compare/datadog-synthetics-alternative" className="hover:underline">vs Datadog Synthetics</Link></li>
                <li><Link href="/compare/pingdom-alternative" className="hover:underline">vs Pingdom</Link></li>
                <li><Link href="/compare/uptimerobot-alternative" className="hover:underline">vs UptimeRobot</Link></li>
              </ul>
            </div>
            <div>
              <div className="font-bold text-slate-900 mb-2">Built For</div>
              <ul className="space-y-1.5 text-slate-700">
                <li><Link href="/for/saas-founders" className="hover:underline">SaaS Startups</Link></li>
                <li><Link href="/for/shopify-dtc-brands" className="hover:underline">Shopify &amp; DTC Stores</Link></li>
                <li><Link href="/for/digital-agencies" className="hover:underline">Marketing &amp; Web Agencies</Link></li>
                <li><Link href="/integrations" className="hover:underline">GitHub Action &amp; Webhooks</Link></li>
              </ul>
            </div>
          </div>
          <div className="border-t border-slate-100 py-4 text-center text-xs text-slate-600">
            FlowSentinel — Flat-rate synthetic conversion monitoring. Automated setup with zero per-run surprise bills.
          </div>
        </footer>
      </body>
    </html>
  );
}
