import { proxyGet } from "@/lib/api-proxy";

export async function GET(request: Request) {
  return proxyGet("/v1/odds-comparison", new URL(request.url).search);
}
