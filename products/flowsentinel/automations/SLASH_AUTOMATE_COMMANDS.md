# FlowSentinel — Copy-Paste `/automation` Commands

Run inside `d:\radha can you buid it\products\flowsentinel`:

1. **Daily 3-Touch Verified Cold Email Batch (Weekdays 5:30 AM local)**
   `/automation 30 5 * * 1-5 cd "d:\radha can you buid it\products\flowsentinel" && npx tsx automations/send-verified-outreach.ts`

2. **Multi-Platform Organic Content Publish (`Dev.to` / `Hashnode` / `X` / `LinkedIn` Tuesdays & Thursdays 9:00 AM)**
   `/automation 0 9 * * 2,4 cd "d:\radha can you buid it\products\flowsentinel" && npx tsx automations/publish-content.ts`

3. **Crisis-Signal Radar Digest (Daily 11:00 AM)**
   `/automation 0 11 * * * cd "d:\radha can you buid it\products\flowsentinel" && npx tsx automations/crisis-signal-radar.ts`

4. **Funnel Telemetry Snapshot (Daily 8:00 PM)**
   `/automation 0 20 * * * cd "d:\radha can you buid it\products\flowsentinel" && npx tsx scripts/funnel-tracker.ts`
