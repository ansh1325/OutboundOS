import type { MetadataRoute } from "next";
import { SEO_PAGES } from "@/lib/seo-catalog";

export default function sitemap(): MetadataRoute.Sitemap {
  const baseUrl = (process.env.NEXT_PUBLIC_APP_URL || "https://flowsentinel.io").replace(/\/$/, "");
  const staticRoutes = ["", "/login", "/integrations"].map((p) => ({
    url: `${baseUrl}${p}`,
    changeFrequency: "weekly" as const,
    priority: p === "" ? 1.0 : 0.7,
  }));
  const pSeoRoutes = SEO_PAGES.map((spec) => ({
    url: `${baseUrl}/${spec.section}/${spec.slug}`,
    changeFrequency: "weekly" as const,
    priority: 0.8,
  }));
  return [...staticRoutes, ...pSeoRoutes];
}
