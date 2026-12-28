import type { Metadata } from "next";
import { AuthForm } from "@/components/AuthForm";

export const metadata: Metadata = {
  title: "Sign In or Create Workspace",
};

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ mode?: string }>;
}) {
  const sp = await searchParams;
  const mode = sp.mode === "signup" ? "signup" : "login";
  return (
    <div className="px-4">
      <AuthForm initialMode={mode} />
    </div>
  );
}
