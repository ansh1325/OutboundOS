import fs from "node:fs";
import path from "node:path";

const DRY_RUN = process.argv.includes("--dry-run");

async function main() {
  const articlePath = path.resolve("marketing/articles/01_http_200_broken_forms.md");
  const articleBody = fs.existsSync(articlePath) ? fs.readFileSync(articlePath, "utf8") : "";
  const title = "Why HTTP 200 OK Uptime Monitors Miss Broken Lead Forms & Checkouts";
  const canonicalUrl = "https://flowsentinel.io/tools/contact-form-checker";

  const xPostText = [
    "Your uptime monitor says 200 OK green while Meta ads send traffic into a broken form or missing DMARC record.",
    "",
    "Run a 20-sec live conversion check on your URL (zero signup):",
    canonicalUrl,
  ].join("\n");

  const linkedInText = [
    "Standard uptime pings only test whether your server returns 200 OK — not whether lead forms, booking embeds, Stripe scripts, or SPF/DMARC still work.",
    "",
    "5-slide teardown attached + free checker:",
    canonicalUrl,
  ].join("\n");

  const commentTriggerWebhookTemplate = {
    triggerKeyword: "CHECK",
    platforms: ["instagram", "facebook"],
    autoPrivateReply:
      "Here is the 20-second live conversion & DMARC checker link (zero signup): https://flowsentinel.io/#proof — reply with your site URL if you want help reading the findings.",
  };

  console.log(`[Publish] Plan summary (dryRun=${DRY_RUN}):`);
  console.log(`- Article ready (${articleBody.length} chars) for Dev.to, Hashnode (HASHNODE_PAT), & Medium canonical import: ${title}`);
  console.log(`- X API v2 thread ready (${xPostText.length} chars)`);
  console.log(`- LinkedIn carousel post ready with slides/slide-1..5.png`);
  console.log(`- Meta / IG Comment-to-DM payload ready (keyword="${commentTriggerWebhookTemplate.triggerKeyword}")`);

  if (DRY_RUN) {
    return;
  }

  if (process.env.DEVTO_API_KEY) {
    const resp = await fetch("https://dev.to/api/articles", {
      method: "POST",
      headers: {
        "api-key": process.env.DEVTO_API_KEY,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        article: {
          title,
          published: true,
          body_markdown: articleBody,
          canonical_url: canonicalUrl,
          tags: ["saas", "webdev", "devops", "monitoring"],
        },
      }),
    });
    console.log(`[Dev.to] HTTP ${resp.status}`);
  }

  if (process.env.HASHNODE_PAT && process.env.HASHNODE_PUBLICATION_ID) {
    const resp = await fetch("https://gql.hashnode.com", {
      method: "POST",
      headers: {
        Authorization: process.env.HASHNODE_PAT,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        query: `mutation PublishPost($input: PublishPostInput!) { publishPost(input: $input) { post { url } } }`,
        variables: {
          input: {
            title,
            publicationId: process.env.HASHNODE_PUBLICATION_ID,
            contentMarkdown: articleBody,
            originalArticleURL: canonicalUrl,
          },
        },
      }),
    });
    console.log(`[Hashnode] HTTP ${resp.status}`);
  }

  if (process.env.X_ACCESS_TOKEN) {
    const resp = await fetch("https://api.twitter.com/2/tweets", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${process.env.X_ACCESS_TOKEN}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ text: xPostText }),
    });
    console.log(`[X API v2] HTTP ${resp.status}`);
  }

  if (process.env.LINKEDIN_ACCESS_TOKEN && process.env.LINKEDIN_AUTHOR_URN) {
    const resp = await fetch("https://api.linkedin.com/v2/ugcPosts", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${process.env.LINKEDIN_ACCESS_TOKEN}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        author: process.env.LINKEDIN_AUTHOR_URN,
        lifecycleState: "PUBLISHED",
        specificContent: {
          "com.linkedin.ugc.ShareContent": {
            shareCommentary: { text: linkedInText },
            shareMediaCategory: "NONE",
          },
        },
        visibility: { "com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC" },
      }),
    });
    console.log(`[LinkedIn API] HTTP ${resp.status}`);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
