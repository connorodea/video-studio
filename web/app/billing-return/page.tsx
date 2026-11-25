import { AuthFrame } from "../components/AuthFrame";
import { button } from "../components/ui";

export const dynamic = "force-dynamic";
export const metadata = { title: "Return from billing" };

export default async function BillingReturnPage({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const raw = await searchParams;
  const cancelled = raw.billing === "cancelled";
  return <AuthFrame>
    <div className="w-full max-w-sm space-y-5">
      <h1 className="font-display text-2xl font-semibold">{cancelled ? "Checkout interrupted" : "Return from billing"}</h1>
      <p className="text-sm text-muted">{cancelled ? "If you want to continue, retry your saved checkout attempt from billing settings." : "Your plan changes only after the server verifies your subscription. Returning here does not confirm payment."}</p>
      {/* A full same-origin navigation lets the existing Strict session cookie be sent after an external return. */}
      {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
      <a href="/settings#billing" className={`${button.primary} w-full`}>Continue to billing settings</a>
    </div>
  </AuthFrame>;
}
