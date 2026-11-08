import { badRequest, intParam, proxyGet } from "@/lib/api-proxy";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ predictionId: string }> },
) {
  const id = intParam((await params).predictionId);
  if (!id) return badRequest("predictionId must be an integer");
  return proxyGet(`/v1/predictions/${id}`, new URL(request.url).search);
}
