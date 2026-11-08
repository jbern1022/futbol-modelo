import { badRequest, intParam, proxyGet } from "@/lib/api-proxy";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ matchId: string }> },
) {
  const id = intParam((await params).matchId);
  if (!id) return badRequest("matchId must be an integer");
  return proxyGet(`/v1/fixtures/${id}/live-winprob`, new URL(request.url).search);
}
