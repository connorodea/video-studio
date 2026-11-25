import type { NextRequest } from "next/server";
import { api } from "@/lib/api";
import { handleBillingProxy } from "@/lib/billingProxy";
import { publicUrl } from "@/lib/publicUrl";

export const dynamic = "force-dynamic";
type Context = { params: Promise<{ action: string }> };

async function forward(req: NextRequest, context: Context): Promise<Response> {
  const { action } = await context.params;
  return handleBillingProxy(req, action, api, publicUrl(req, "/").origin);
}

export const GET = forward;
export const POST = forward;
