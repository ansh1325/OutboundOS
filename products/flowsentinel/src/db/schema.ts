import {
  pgTable,
  serial,
  text,
  integer,
  boolean,
  timestamp,
  uuid,
  primaryKey,
  uniqueIndex,
} from "drizzle-orm/pg-core";

export const users = pgTable("users", {
  id: uuid("id").defaultRandom().primaryKey(),
  email: text("email").notNull().unique(),
  name: text("name").notNull(),
  passwordHash: text("password_hash").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
});

export const workspaces = pgTable("workspaces", {
  id: uuid("id").defaultRandom().primaryKey(),
  name: text("name").notNull(),
  plan: text("plan").notNull().default("free"), // "free" | "starter" | "growth"
  maxMonitors: integer("max_monitors").notNull().default(1),
  checkIntervalMinutes: integer("check_interval_minutes").notNull().default(1440),
  whiteLabel: boolean("white_label").notNull().default(false),
  billingCustomerId: text("billing_customer_id"),
  billingSubscriptionId: text("billing_subscription_id"),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
});

export const workspaceMembers = pgTable(
  "workspace_members",
  {
    id: uuid("id").defaultRandom().primaryKey(),
    workspaceId: uuid("workspace_id")
      .notNull()
      .references(() => workspaces.id, { onDelete: "cascade" }),
    userId: uuid("user_id")
      .notNull()
      .references(() => users.id, { onDelete: "cascade" }),
    role: text("role").notNull().default("owner"),
    createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
  },
  (t) => [uniqueIndex("wm_workspace_user_idx").on(t.workspaceId, t.userId)],
);

export const sessions = pgTable("sessions", {
  id: uuid("id").defaultRandom().primaryKey(),
  userId: uuid("user_id")
    .notNull()
    .references(() => users.id, { onDelete: "cascade" }),
  tokenHash: text("token_hash").notNull().unique(),
  expiresAt: timestamp("expires_at", { withTimezone: true }).notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
});

export const monitors = pgTable("monitors", {
  id: uuid("id").defaultRandom().primaryKey(),
  workspaceId: uuid("workspace_id")
    .notNull()
    .references(() => workspaces.id, { onDelete: "cascade" }),
  name: text("name").notNull(),
  targetUrl: text("target_url").notNull(),
  flowType: text("flow_type").notNull().default("lead_form"), // "lead_form" | "checkout" | "booking" | "webhook"
  checkDnsAuth: boolean("check_dns_auth").notNull().default(true),
  isActive: boolean("is_active").notNull().default(true),
  publicReportSlug: text("public_report_slug").notNull().unique(),
  lastStatus: text("last_status").notNull().default("pending"), // "healthy" | "degraded" | "failing" | "pending"
  lastLatencyMs: integer("last_latency_ms").notNull().default(0),
  lastSummary: text("last_summary").notNull().default(""),
  lastCheckedAt: timestamp("last_checked_at", { withTimezone: true }),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
});

export const checkRuns = pgTable("check_runs", {
  id: serial("id").primaryKey(),
  workspaceId: uuid("workspace_id")
    .notNull()
    .references(() => workspaces.id, { onDelete: "cascade" }),
  monitorId: uuid("monitor_id")
    .notNull()
    .references(() => monitors.id, { onDelete: "cascade" }),
  status: text("status").notNull(), // "healthy" | "degraded" | "failing"
  httpCode: integer("http_code").notNull().default(0),
  latencyMs: integer("latency_ms").notNull().default(0),
  formsDetected: integer("forms_detected").notNull().default(0),
  bookingWidgetsJson: text("booking_widgets_json").notNull().default("[]"),
  checkoutSignalsJson: text("checkout_signals_json").notNull().default("[]"),
  dnsAuthJson: text("dns_auth_json").notNull().default("{}"),
  findingsJson: text("findings_json").notNull().default("[]"),
  alertDispatched: boolean("alert_dispatched").notNull().default(false),
  checkedAt: timestamp("checked_at", { withTimezone: true }).defaultNow().notNull(),
});

export const auditLedger = pgTable("audit_ledger", {
  id: serial("id").primaryKey(),
  workspaceId: uuid("workspace_id")
    .notNull()
    .references(() => workspaces.id, { onDelete: "cascade" }),
  eventType: text("event_type").notNull(),
  payloadJson: text("payload_json").notNull(),
  prevHash: text("prev_hash").notNull(),
  eventHash: text("event_hash").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
});

export const alertChannels = pgTable("alert_channels", {
  id: uuid("id").defaultRandom().primaryKey(),
  workspaceId: uuid("workspace_id")
    .notNull()
    .references(() => workspaces.id, { onDelete: "cascade" }),
  channelType: text("channel_type").notNull(), // "email" | "slack" | "telegram" | "discord" | "webhook"
  destination: text("destination").notNull(),
  isEnabled: boolean("is_enabled").notNull().default(true),
  createdAt: timestamp("created_at", { withTimezone: true }).defaultNow().notNull(),
});

export const processedPaymentEvents = pgTable("processed_payment_events", {
  eventId: text("event_id").primaryKey(),
  provider: text("provider").notNull(),
  workspaceId: uuid("workspace_id"),
  processedAt: timestamp("processed_at", { withTimezone: true }).defaultNow().notNull(),
});

export const rateLimitBuckets = pgTable(
  "rate_limit_buckets",
  {
    bucketKey: text("bucket_key").notNull(),
    windowStart: text("window_start").notNull(),
    count: integer("count").notNull().default(1),
  },
  (t) => [primaryKey({ columns: [t.bucketKey, t.windowStart] })],
);
