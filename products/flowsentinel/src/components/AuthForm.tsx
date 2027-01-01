"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";

export function AuthForm({ initialMode = "login", selectedPlan }: { initialMode?: "login" | "signup"; selectedPlan?: "starter" | "growth" }) {
  const router = useRouter();
  const [mode, setMode] = useState<"login" | "signup">(initialMode);

  useEffect(() => {
    setMode(initialMode);
  }, [initialMode]);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const endpoint = mode === "signup" ? "/api/auth/signup" : "/api/auth/login";
    const payload =
      mode === "signup"
        ? { email, name, workspaceName: workspaceName || undefined, password }
        : { email, password };

    try {
      const resp = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = (await resp.json()) as { ok?: boolean; error?: string };
      if (!resp.ok || !data.ok) {
        setError(data.error || "Authentication failed");
        return;
      }
      router.push(selectedPlan ? `/dashboard?intentPlan=${selectedPlan}` : "/dashboard");
      router.refresh();
    } catch {
      setError("Network error during authentication");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="max-w-md mx-auto my-12 bg-white border border-slate-200 rounded-2xl p-8 shadow-sm space-y-6">
      <div>
        <h1 className="text-2xl font-extrabold text-slate-900">
          {mode === "signup" ? "Create your FlowSentinel workspace" : "Sign in to FlowSentinel"}
        </h1>
        <p className="text-sm text-slate-600 mt-1">
          {selectedPlan
            ? `Selected ${selectedPlan.toUpperCase()} tier — activate inside your dashboard in 1 click.`
            : "Self-serve automated monitoring — live in under 60 seconds."}
        </p>
      </div>

      <div className="flex rounded-xl bg-slate-100 p-1 text-xs font-bold">
        <button
          type="button"
          aria-pressed={mode === "login"}
          onClick={() => {
            setMode("login");
            setError("");
          }}
          className={`flex-1 py-2 rounded-lg transition ${mode === "login" ? "bg-white text-slate-900 shadow-sm" : "text-slate-600"}`}
        >
          Sign In
        </button>
        <button
          type="button"
          aria-pressed={mode === "signup"}
          onClick={() => {
            setMode("signup");
            setError("");
          }}
          className={`flex-1 py-2 rounded-lg transition ${mode === "signup" ? "bg-white text-slate-900 shadow-sm" : "text-slate-600"}`}
        >
          Create Free Account
        </button>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-sm text-rose-900">
          {error}
        </div>
      )}

      <form onSubmit={onSubmit} className="space-y-4 text-sm">
        {mode === "signup" && (
          <>
            <div>
              <label htmlFor="authName" className="block font-semibold text-slate-800 mb-1">
                Your Name
              </label>
              <input
                id="authName"
                type="text"
                autoComplete="name"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-slate-900"
                placeholder="Ansh Tiwari"
              />
            </div>
            <div>
              <label htmlFor="authWs" className="block font-semibold text-slate-800 mb-1">
                Workspace / Company (Optional)
              </label>
              <input
                id="authWs"
                type="text"
                value={workspaceName}
                onChange={(e) => setWorkspaceName(e.target.value)}
                className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-slate-900"
                placeholder="Acme SaaS"
              />
            </div>
          </>
        )}

        <div>
          <label htmlFor="authEmail" className="block font-semibold text-slate-800 mb-1">
            Work Email
          </label>
          <input
            id="authEmail"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-slate-900"
            placeholder="founder@company.com"
          />
        </div>

        <div>
          <label htmlFor="authPass" className="block font-semibold text-slate-800 mb-1">
            Password
          </label>
          <input
            id="authPass"
            type="password"
            autoComplete={mode === "signup" ? "new-password" : "current-password"}
            required
            minLength={8}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-slate-900"
            placeholder="Minimum 8 characters"
          />
        </div>

        <button
          type="submit"
          disabled={busy}
          className="w-full py-3 rounded-xl bg-slate-900 hover:bg-slate-800 disabled:opacity-60 text-white font-bold transition"
        >
          {busy ? "Please wait..." : mode === "signup" ? "Create Workspace →" : "Sign In →"}
        </button>
      </form>
    </div>
  );
}
