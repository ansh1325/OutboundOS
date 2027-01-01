import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { DashboardClient } from "@/components/DashboardClient";
import { getCurrentAuth } from "@/lib/security/auth";

export const metadata: Metadata = {
  title: "Conversion Monitors & Alerts Dashboard",
};

export const dynamic = "force-dynamic";

export default async function DashboardPage() {
  const auth = await getCurrentAuth();
  if (!auth) {
    redirect("/login");
  }
  return <DashboardClient />;
}
