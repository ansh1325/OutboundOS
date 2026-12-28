import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { LiveProofWorkbench } from "@/components/LiveProofWorkbench";
import { findSeoPage, SEO_PAGES } from "@/lib/seo-catalog";

export function generateStaticParams() {
  return SEO_PAGES.filter((p) => p.section === "tools").map((p) => ({ slug: p.slug }));
}

export async function generateMetadata({ params }: { params: Promise<{ slug: string }> }): Promise<Metadata> {
  const { slug } = await params;
  const spec = findSeoPage("tools", slug);
  return {
    title: spec?.title || "Conversion Check Tool",
    description: spec?.subtitle,
  };
}

export default async function ToolSeoPage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  const spec = findSeoPage("tools", slug);
  if (!spec) notFound();

  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-6 py-10 space-y-8">
      <div className="space-y-3">
        <div className="text-xs font-bold uppercase tracking-wider text-blue-700">FlowSentinel Diagnostic Utility</div>
        <h1 className="text-3xl sm:text-4xl font-extrabold text-slate-950">{spec.h1}</h1>
        <p className="text-base text-slate-700 leading-relaxed">{spec.subtitle}</p>
      </div>
      <LiveProofWorkbench />
      <ul className="grid grid-cols-1 md:grid-cols-3 gap-4 text-sm">
        {spec.bullets.map((b, i) => (
          <li key={i} className="bg-white border border-slate-200 rounded-xl p-4 text-slate-700">
            {b}
          </li>
        ))}
      </ul>
    </div>
  );
}
