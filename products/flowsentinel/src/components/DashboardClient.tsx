"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";

interface MonitorRow {
  id: string;
  name: string;
  targetUrl: string;
  flowType: string;
  isActive?: boolean;
  lastStatus: string;
  lastLatencyMs: number;
  lastSummary: string;
  publicReportSlug: string;
}

interface CheckRunHistoryRow {
  id: number;
  status: string;
  httpCode: number;
  latencyMs: number;
  formsDetected: number;
  checkedAt: string;
}

interface AlertRow {
  id: string;
  channelType: string;
  destination: string;
}

interface WorkspaceInfo {
  id: string;
  name: string;
  plan: string;
  maxMonitors: number;
  whiteLabel: boolean;
}

interface BillingProviderFlags {
  dodo?: boolean;
  stripe?: boolean;
  paypal?: boolean;
}

const ALERT_PLACEHOLDERS: Record<"slack" | "telegram" | "email" | "discord" | "webhook", string> = {
  slack: "https://hooks.slack.com/services/T000/B000/XXXX",
  telegram: "-1001234567890 (numeric chat ID)",
  email: "ops@yourdomain.com",
  discord: "https://discord.com/api/webhooks/...",
  webhook: "https://api.yourdomain.com/hooks/flowsentinel",
};

export function DashboardClient() {
  const router = useRouter();
  const [workspace, setWorkspace] = useState<WorkspaceInfo | null>(null);
  const [billingProviders, setBillingProviders] = useState<BillingProviderFlags>({});
  const [monitors, setMonitors] = useState<MonitorRow[]>([]);
  const [alerts, setAlerts] = useState<AlertRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const [historyMonitorId, setHistoryMonitorId] = useState<string | null>(null);
  const [historyRuns, setHistoryRuns] = useState<CheckRunHistoryRow[]>([]);

  const [mName, setMName] = useState("");
  const [mUrl, setMUrl] = useState("");
  const [mType, setMType] = useState<"lead_form" | "checkout" | "booking" | "webhook">("lead_form");

  const [aType, setAType] = useState<"slack" | "telegram" | "email" | "discord" | "webhook">("slack");
  const [aDest, setADest] = useState("");

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [mResp, aResp] = await Promise.all([fetch("/api/monitors"), fetch("/api/alerts")]);
      if (mResp.status === 401) {
        router.push("/login");
        return;
      }
      const mData = (await mResp.json()) as {
        workspace?: WorkspaceInfo;
        billingProviders?: BillingProviderFlags;
        monitors?: MonitorRow[];
      };
      const aData = (await aResp.json()) as { channels?: AlertRow[] };
      if (mData.workspace) setWorkspace(mData.workspace);
      if (mData.billingProviders) setBillingProviders(mData.billingProviders);
      setMonitors(mData.monitors || []);
      setAlerts(aData.channels || []);
    } catch {
      setError("Failed to load workspace telemetry");
    } finally {
      setLoading(false);
    }
  }, [router]);

  useEffect(() => {
    const qs = new URLSearchParams(window.location.search);
    const up = qs.get("upgraded");
    const canceled = qs.get("checkout");
    const intent = qs.get("intentPlan");
    if (up) {
      setNotice(`Checkout submitted for ${up.toUpperCase()} plan. Quota activates automatically once payment webhook confirms.`);
    } else if (canceled === "canceled") {
      setNotice("Checkout was canceled. Your workspace remains active on your current plan.");
    } else if (intent === "starter" || intent === "growth") {
      setNotice(`Workspace ready — click "Upgrade ${intent === "growth" ? "Growth" : "Starter"}" above to complete activation.`);
    }
    void loadAll();
  }, [loadAll]);

  async function addMonitor(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setNotice("");
    setBusyKey("add-monitor");
    try {
      const resp = await fetch("/api/monitors", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: mName, targetUrl: mUrl, flowType: mType, checkDnsAuth: true }),
      });
      const data = (await resp.json()) as { ok?: boolean; error?: string };
      if (!resp.ok || !data.ok) {
        setError(data.error || "Could not create monitor");
        return;
      }
      setMName("");
      setMUrl("");
      setNotice("Monitor added and initial check completed.");
      await loadAll();
    } catch {
      setError("Network error while creating monitor");
    } finally {
      setBusyKey("");
    }
  }

  async function runMonitorNow(id: string) {
    setNotice("");
    setError("");
    setBusyKey(`run:${id}`);
    try {
      const resp = await fetch(`/api/monitors/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ runNow: true }),
      });
      if (resp.ok) {
        setNotice("Live check updated.");
        await loadAll();
        if (historyMonitorId === id) {
          await toggleHistory(id, true);
        }
      } else {
        const d = (await resp.json().catch(() => ({}))) as { error?: string };
        setError(d.error || "Check failed");
      }
    } catch {
      setError("Network error while running live check");
    } finally {
      setBusyKey("");
    }
  }

  async function toggleMonitorActive(mon: MonitorRow) {
    setError("");
    setNotice("");
    setBusyKey(`pause:${mon.id}`);
    try {
      const nextActive = mon.isActive === false;
      const resp = await fetch(`/api/monitors/${mon.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ isActive: nextActive }),
      });
      if (resp.ok) {
        setNotice(nextActive ? `Resumed monitor "${mon.name}".` : `Paused monitor "${mon.name}".`);
        await loadAll();
      } else {
        const d = (await resp.json().catch(() => ({}))) as { error?: string };
        setError(d.error || "Could not update monitor state");
      }
    } catch {
      setError("Network error while updating monitor");
    } finally {
      setBusyKey("");
    }
  }

  async function toggleHistory(id: string, forceOpen = false) {
    if (!forceOpen && historyMonitorId === id) {
      setHistoryMonitorId(null);
      setHistoryRuns([]);
      return;
    }
    setBusyKey(`hist:${id}`);
    try {
      const resp = await fetch(`/api/monitors/${id}`);
      const data = (await resp.json()) as { ok?: boolean; history?: CheckRunHistoryRow[] };
      if (resp.ok && data.ok) {
        setHistoryMonitorId(id);
        setHistoryRuns(data.history || []);
      }
    } catch {
      setError("Failed to fetch monitor check history");
    } finally {
      setBusyKey("");
    }
  }

  async function deleteMonitor(id: string) {
    setError("");
    setBusyKey(`del:${id}`);
    try {
      const resp = await fetch(`/api/monitors/${id}`, { method: "DELETE" });
      if (resp.ok) {
        if (historyMonitorId === id) {
          setHistoryMonitorId(null);
          setHistoryRuns([]);
        }
        setNotice("Monitor removed.");
        await loadAll();
      } else {
        const d = (await resp.json().catch(() => ({}))) as { error?: string };
        setError(d.error || "Could not remove monitor");
      }
    } catch {
      setError("Network error while removing monitor");
    } finally {
      setBusyKey("");
    }
  }

  async function addAlert(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusyKey("add-alert");
    try {
      const resp = await fetch("/api/alerts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channelType: aType, destination: aDest }),
      });
      const data = (await resp.json()) as { ok?: boolean; error?: string };
      if (!resp.ok || !data.ok) {
        setError(data.error || "Could not save alert channel");
        return;
      }
      setADest("");
      setNotice("Alert destination saved.");
      await loadAll();
    } catch {
      setError("Network error while saving alert destination");
    } finally {
      setBusyKey("");
    }
  }

  async function deleteAlert(id: string) {
    setError("");
    setBusyKey(`del-alert:${id}`);
    try {
      const resp = await fetch(`/api/alerts?id=${encodeURIComponent(id)}`, { method: "DELETE" });
      if (resp.ok) {
        setNotice("Alert channel removed.");
        await loadAll();
      } else {
        const d = (await resp.json().catch(() => ({}))) as { error?: string };
        setError(d.error || "Could not delete alert channel");
      }
    } catch {
      setError("Network error while removing alert channel");
    } finally {
      setBusyKey("");
    }
  }

  const preferredProvider: "dodo" | "stripe" | "paypal" = billingProviders.stripe
    ? "stripe"
    : billingProviders.dodo
      ? "dodo"
      : billingProviders.paypal
        ? "paypal"
        : "dodo";
  const anyBillingConfigured = Boolean(billingProviders.dodo || billingProviders.stripe || billingProviders.paypal);

  async function startUpgrade(plan: "starter" | "growth") {
    setError("");
    setBusyKey(`upgrade:${plan}`);
    try {
      const resp = await fetch("/api/billing/checkout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ plan, provider: preferredProvider }),
      });
      const data = (await resp.json()) as { checkoutUrl?: string; error?: string };
      if (resp.ok && data.checkoutUrl) {
        window.location.href = data.checkoutUrl;
      } else {
        setError(data.error || "Billing provider credentials not yet configured.");
      }
    } catch {
      setError("Network error while initializing checkout.");
    } finally {
      setBusyKey("");
    }
  }

  async function copyReportUrl(slug: string) {
    const rptUrl = `${window.location.origin}/report/${slug}`;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(rptUrl);
        setNotice("Public report link copied.");
      } else {
        setError("Clipboard unavailable — open the Public Status Report link directly.");
      }
    } catch {
      setError("Could not copy report link.");
    }
  }

  async function signOut() {
    await fetch("/api/auth/logout", { method: "POST" });
    router.push("/");
  }

  if (loading && !workspace) {
    return <div className="max-w-6xl mx-auto px-4 py-12 text-sm text-slate-600">Loading workspace...</div>;
  }

  return (
    <div className="max-w-6xl mx-auto px-4 sm:px-6 py-8 space-y-8">
      <div className="bg-white border border-slate-200 rounded-2xl p-6 flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-slate-900">{workspace?.name || "Workspace"}</h1>
          <p className="text-sm text-slate-600 mt-0.5">
            Plan: <strong className="uppercase text-slate-900">{workspace?.plan}</strong> • Monitors used:{" "}
            <strong>
              {monitors.length} / {workspace?.maxMonitors ?? 1}
            </strong>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {workspace?.plan === "free" && (
            <>
              <button
                type="button"
                disabled={busyKey === "upgrade:starter"}
                onClick={() => void startUpgrade("starter")}
                title={anyBillingConfigured ? "Self-serve upgrade" : "Requires DODO_*, STRIPE_*, or PAYPAL_* env keys"}
                className="px-4 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white font-bold"
              >
                {busyKey === "upgrade:starter" ? "Opening Checkout..." : "Upgrade Starter ($39/mo)"}
              </button>
              <button
                type="button"
                disabled={busyKey === "upgrade:growth"}
                onClick={() => void startUpgrade("growth")}
                title={anyBillingConfigured ? "Self-serve upgrade" : "Requires DODO_*, STRIPE_*, or PAYPAL_* env keys"}
                className="px-4 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 disabled:opacity-60 text-white font-bold"
              >
                {busyKey === "upgrade:growth" ? "Opening Checkout..." : "Upgrade Growth ($79/mo)"}
              </button>
            </>
          )}
          {workspace?.plan === "starter" && (
            <button
              type="button"
              disabled={busyKey === "upgrade:growth"}
              onClick={() => void startUpgrade("growth")}
              className="px-4 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 disabled:opacity-60 text-white font-bold"
            >
              {busyKey === "upgrade:growth" ? "Opening Checkout..." : "Upgrade to Growth ($79/mo)"}
            </button>
          )}
          <button
            type="button"
            onClick={() => void signOut()}
            className="px-3.5 py-2 rounded-lg border border-slate-300 text-slate-700 hover:bg-slate-100 font-semibold"
          >
            Sign Out
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-sm text-rose-900 font-medium">
          {error}
        </div>
      )}
      {notice && (
        <div role="status" className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-200 text-sm text-emerald-900 font-medium">
          {notice}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div className="lg:col-span-7 space-y-6">
          <form onSubmit={addMonitor} className="bg-white border border-slate-200 rounded-2xl p-6 space-y-4">
            <h2 className="text-lg font-extrabold text-slate-900">Add Conversion-Flow Monitor</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
              <div>
                <label htmlFor="monName" className="block font-semibold text-slate-700 mb-1">
                  Flow Label
                </label>
                <input
                  id="monName"
                  required
                  value={mName}
                  onChange={(e) => setMName(e.target.value)}
                  placeholder="Pricing & Stripe Checkout"
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-slate-900"
                />
              </div>
              <div>
                <label htmlFor="monType" className="block font-semibold text-slate-700 mb-1">
                  Flow Type
                </label>
                <select
                  id="monType"
                  value={mType}
                  onChange={(e) => setMType(e.target.value as "lead_form" | "checkout" | "booking" | "webhook")}
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-slate-900 bg-white"
                >
                  <option value="lead_form">Lead Capture Form</option>
                  <option value="checkout">Checkout / Cart Flow</option>
                  <option value="booking">Calendar Booking Embed</option>
                  <option value="webhook">Public Webhook / Endpoint</option>
                </select>
              </div>
            </div>
            <div className="flex flex-col sm:flex-row gap-3 text-sm">
              <label htmlFor="monUrl" className="sr-only">
                Public target URL
              </label>
              <input
                id="monUrl"
                required
                value={mUrl}
                onChange={(e) => setMUrl(e.target.value)}
                placeholder="https://yoursite.com/pricing"
                className="flex-1 rounded-xl border border-slate-300 px-3 py-2 text-slate-900"
              />
              <button
                type="submit"
                disabled={busyKey === "add-monitor"}
                className="px-5 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 disabled:opacity-60 text-white font-bold"
              >
                {busyKey === "add-monitor" ? "Adding..." : "Add Monitor"}
              </button>
            </div>
          </form>

          <div className="space-y-3">
            <h2 className="text-lg font-extrabold text-slate-900">Active Monitors</h2>
            {monitors.length === 0 ? (
              <div className="bg-white border border-slate-200 rounded-2xl p-6 text-sm text-slate-600">
                No monitors configured yet. Add your primary landing, booking, or checkout URL above.
              </div>
            ) : (
              monitors.map((mon) => {
                const statusBadge =
                  mon.lastStatus === "healthy"
                    ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                    : mon.lastStatus === "degraded"
                      ? "bg-amber-50 text-amber-900 border-amber-200"
                      : mon.lastStatus === "failing"
                        ? "bg-rose-50 text-rose-900 border-rose-200"
                        : "bg-slate-100 text-slate-800 border-slate-200";
                const isPaused = mon.isActive === false;
                return (
                <div key={mon.id} className="bg-white border border-slate-200 rounded-2xl p-5 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0 max-w-full">
                      <div className="flex items-center gap-2">
                        <span className="font-bold text-slate-900">{mon.name}</span>
                        {isPaused && (
                          <span className="px-2 py-0.5 rounded bg-slate-200 text-slate-800 text-[10px] font-bold uppercase">
                            Paused
                          </span>
                        )}
                      </div>
                      <div className="font-mono text-xs text-slate-600 break-all">{mon.targetUrl}</div>
                    </div>
                    <span className={`px-2.5 py-1 rounded-full text-xs font-bold uppercase border ${statusBadge}`}>
                      {mon.lastStatus} • {mon.lastLatencyMs}ms
                    </span>
                  </div>
                  <p className="text-xs text-slate-700">{mon.lastSummary || "Pending first scheduled check."}</p>
                  <div className="flex flex-wrap items-center gap-3 pt-1 text-xs font-semibold">
                    <button
                      type="button"
                      disabled={busyKey === `run:${mon.id}`}
                      onClick={() => void runMonitorNow(mon.id)}
                      className="text-blue-700 hover:underline disabled:opacity-50"
                    >
                      {busyKey === `run:${mon.id}` ? "Checking..." : "Run Check Now"}
                    </button>
                    <button
                      type="button"
                      disabled={busyKey === `pause:${mon.id}`}
                      onClick={() => void toggleMonitorActive(mon)}
                      className="text-slate-700 hover:underline disabled:opacity-50"
                    >
                      {isPaused ? "Resume" : "Pause"}
                    </button>
                    <button
                      type="button"
                      onClick={() => void toggleHistory(mon.id)}
                      className="text-slate-700 hover:underline"
                    >
                      {historyMonitorId === mon.id ? "Hide History" : "Check History"}
                    </button>
                    <Link href={`/report/${mon.publicReportSlug}`} className="text-emerald-700 hover:underline">
                      Public Report →
                    </Link>
                    <button
                      type="button"
                      onClick={() => void copyReportUrl(mon.publicReportSlug)}
                      className="text-slate-700 hover:underline"
                    >
                      Copy Link
                    </button>
                    <button
                      type="button"
                      disabled={busyKey === `del:${mon.id}`}
                      onClick={() => void deleteMonitor(mon.id)}
                      className="text-rose-700 hover:underline ml-auto disabled:opacity-50"
                    >
                      Remove
                    </button>
                  </div>

                  {historyMonitorId === mon.id && (
                    <div className="mt-2 pt-2 border-t border-slate-100 space-y-1.5 text-xs">
                      <div className="font-bold text-slate-800">Recent Automated &amp; On-Demand Runs</div>
                      {historyRuns.length === 0 ? (
                        <div className="text-slate-600">No check runs recorded yet.</div>
                      ) : (
                        <ul className="space-y-1">
                          {historyRuns.slice(0, 6).map((hr) => (
                            <li key={hr.id} className="flex flex-wrap justify-between gap-2 text-slate-700 bg-slate-50 px-2.5 py-1.5 rounded-lg">
                              <span className="font-bold uppercase">{hr.status}</span>
                              <span>HTTP {hr.httpCode} • {hr.latencyMs}ms • {hr.formsDetected} form(s)</span>
                              <span className="font-mono text-[11px] text-slate-600">{new Date(hr.checkedAt).toLocaleString()}</span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}
                </div>
                );
              })
            )}
          </div>
        </div>

        <div className="lg:col-span-5 space-y-6">
          <form onSubmit={addAlert} className="bg-white border border-slate-200 rounded-2xl p-6 space-y-4">
            <h2 className="text-lg font-extrabold text-slate-900">Instant Alert Destinations</h2>
            <div className="space-y-3 text-sm">
              <div>
                <label htmlFor="alType" className="block font-semibold text-slate-700 mb-1">
                  Channel
                </label>
                <select
                  id="alType"
                  value={aType}
                  onChange={(e) => setAType(e.target.value as "slack" | "telegram" | "email" | "discord" | "webhook")}
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-slate-900 bg-white"
                >
                  <option value="slack">Slack Incoming Webhook</option>
                  <option value="telegram">Telegram Chat ID</option>
                  <option value="email">Alert Email</option>
                  <option value="discord">Discord Webhook</option>
                  <option value="webhook">Custom HTTPS Webhook</option>
                </select>
              </div>
              <div>
                <label htmlFor="alDest" className="block font-semibold text-slate-700 mb-1">
                  {aType === "email"
                    ? "Alert Email Address"
                    : aType === "telegram"
                      ? "Numeric Telegram Chat ID"
                      : "Destination HTTPS Webhook URL"}
                </label>
                <input
                  id="alDest"
                  required
                  value={aDest}
                  onChange={(e) => setADest(e.target.value)}
                  placeholder={ALERT_PLACEHOLDERS[aType]}
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-slate-900"
                />
              </div>
              <button
                type="submit"
                disabled={busyKey === "add-alert"}
                className="w-full py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 disabled:opacity-60 text-white font-bold"
              >
                {busyKey === "add-alert" ? "Saving..." : "Save Alert Channel"}
              </button>
            </div>

            <div className="pt-2 space-y-2">
              {alerts.length === 0 ? (
                <div className="text-xs text-slate-600 p-3 rounded-lg bg-slate-50 border border-slate-200">
                  No alert channels added yet. Add Slack, Telegram, Discord, Email, or Webhook above to receive instant alerts.
                </div>
              ) : (
                alerts.map((al) => (
                  <div key={al.id} className="text-xs p-2.5 rounded-lg bg-slate-50 border border-slate-200 flex items-center justify-between gap-2">
                    <span className="font-bold uppercase text-slate-700 shrink-0">{al.channelType}</span>
                    <span className="font-mono text-slate-600 truncate flex-1">{al.destination}</span>
                    <button
                      type="button"
                      disabled={busyKey === `del-alert:${al.id}`}
                      onClick={() => void deleteAlert(al.id)}
                      className="text-rose-700 hover:underline font-semibold shrink-0 disabled:opacity-50"
                    >
                      Remove
                    </button>
                  </div>
                ))
              )}
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
