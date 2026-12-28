import fs from "node:fs";
import path from "node:path";

interface HnHit {
  objectID: string;
  title?: string;
  url?: string;
  author?: string;
  created_at?: string;
}

const DRY_RUN = process.argv.includes("--dry-run");

const INTENT_TERMS = [
  "contact form",
  "broken form",
  "checkout",
  "uptime monitor",
  "datadog pricing",
  "pingdom",
  "dmarc",
  "lost leads",
];

function matchesRelevantTopic(text: string): boolean {
  const low = (text || "").toLowerCase();
  if (low.includes("windows 11") || low.includes("llm benchmark")) return false;
  return INTENT_TERMS.some((k) => low.includes(k));
}

async function fetchHnIntentStories(): Promise<Array<{ source: string; title: string; url: string; draftReply: string }>> {
  const results: Array<{ source: string; title: string; url: string; draftReply: string }> = [];
  if (DRY_RUN) {
    results.push({
      source: "HN (dry-run sample)",
      title: "Ask HN: Best simple monitor that actually checks checkout / contact form submissions without Datadog billing?",
      url: "https://news.ycombinator.com/item?id=sample",
      draftReply:
        "If you want flat pricing without per-test-run surprises, check HTTP code, HTML <form> bindings, booking/payment tags, plus live SPF/DMARC auth (since missing DMARC quietly drops form notifications). We built FlowSentinel for this — you can test any public URL free in 20s at flowsentinel.io/#proof.",
    });
    return results;
  }

  for (const term of ["broken form", "datadog pricing", "checkout down"]) {
    try {
      const q = encodeURIComponent(term);
      const resp = await fetch(`https://hn.algolia.com/api/v1/search_by_date?query=${q}&tags=story&hitsPerPage=8`);
      if (!resp.ok) continue;
      const data = (await resp.json()) as { hits?: HnHit[] };
      for (const h of data.hits || []) {
        const title = (h.title || "").trim();
        if (!matchesRelevantTopic(title)) continue;
        results.push({
          source: "Hacker News",
          title,
          url: h.url || `https://news.ycombinator.com/item?id=${h.objectID}`,
          draftReply: `Saw your note on "${title.slice(0, 80)}". Standard 200 OK ping tools often miss silent <form> action or DNS DMARC drops — built a flat-rate 20s conversion checker at flowsentinel.io/#proof if useful.`,
        });
      }
    } catch {
      // skip transient lookup error
    }
  }
  return results;
}

async function main() {
  const hits = await fetchHnIntentStories();
  const outPath = path.resolve("marketing/crisis_signal_digest.md");
  const lines = [
    `# FlowSentinel Crisis-Signal Radar Digest (${new Date().toISOString()})`,
    "",
    `Strictly filtered via \`tags=story\` + exact form/checkout/monitoring pain keywords.`,
    "",
  ];
  for (const item of hits) {
    lines.push(`## [${item.source}] ${item.title}`);
    lines.push(`- URL: ${item.url}`);
    lines.push(`- Tailored Reply Draft: ${item.draftReply}`);
    lines.push("");
  }
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, lines.join("\n"), "utf8");
  console.log(`[Radar] Wrote ${hits.length} matched signal(s) to ${outPath} (dryRun=${DRY_RUN}).`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
