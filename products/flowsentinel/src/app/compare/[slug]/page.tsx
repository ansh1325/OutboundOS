import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { LiveProofWorkbench } from "@/components/LiveProofWorkbench";
import { findSeoPage, SEO_PAGES } from "@/lib/seo-catalog";

export function generateStaticParams() {
  return SEO_PAGES.filter((p) => p.section === "compare").map((p) => ({ slug: p.slug }));
}

export async function generateMetadata({ params }: { params: Promise<{ slug: string }> }): Promise<Metadata> {
  const { slug } = await params;
  const spec = findSeoPage("compare", slug);
  return {
    title: spec?.title || "Compare FlowSentinel",
    description: spec?.subtitle,
  };
}

export default async function CompareSeoPage({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  const spec = findSeoPage("compare", slug);
  if (!spec) notFound();

  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-6 py-10 space-y-8">
      <div className="space-y-3">
        <div className="text-xs font-bold uppercase tracking-wider text-blue-700">Side-by-Side Comparison</div>
        <h1 className="text-3xl sm:text-4xl font-extrabold text-slate-950">{spec.h1}</h1>
        <p className="text-base text-slate-700 leading-relaxed">{spec.subtitle}</p>
      </div>

      {spec.comparisonRows && (
        <div className="overflow-x-auto bg-white border border-slate-200 rounded-2xl">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 border-b border-slate-200">
              <tr>
                <th className="p-4 font-bold text-slate-900">Capability</th>
                <th className="p-4 font-bold text-slate-700">Legacy / Enterprise Tool</th>
                <th className="p-4 font-bold text-blue-800">FlowSentinel</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {spec.comparisonRows.map((row, idx) => (
                <tr key={idx}>
                  <td className="p-4 font-semibold text-slate-900">{row.metric}</td>
                  <td className="p-4 text-slate-600">{row.incumbent}</td>
                  <td className="p-4 font-semibold text-emerald-800">{row.flowsentinel}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <LiveProofWorkbench />
    </div>
  );
}
