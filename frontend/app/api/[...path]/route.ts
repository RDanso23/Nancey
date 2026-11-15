import { proxyApiRequest } from "../../apiProxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function handle(request: Request, context: { params: Promise<{ path: string[] }> }) {
  return proxyApiRequest(request, (await context.params).path);
}

export { handle as GET, handle as POST };
