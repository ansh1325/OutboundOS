import type { Metadata } from "next";
import { AuthForm } from "@/components/AuthForm";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Sign In or Create Workspace",
};

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ mode?: string; plan?: string }>;
}) {
  const sp = await searchParams;
  const mode = sp.mode === "signup" ? "signup" : "login";
  const plan = sp.plan === "starter" || sp.plan === "growth" ? sp.plan : undefined;
  return (
    <div className="px-4">
      <AuthForm key={`${mode}:${plan ?? "none"}`} initialMode={mode} selectedPlan={plan} />
    </div>
  );
}
