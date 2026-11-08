import { proxyGet } from "@/lib/api-proxy";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ name: string }> },
) {
  const { name } = await params;
  return proxyGet(`/v1/teams/${encodeURIComponent(name)}`, new URL(request.url).search);
}
