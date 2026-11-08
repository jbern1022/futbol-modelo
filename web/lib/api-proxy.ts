// Read-only pass-through from the public /api/* paths to the FastAPI backend.
//
// Only routes that web/app/api/**/route.ts explicitly wires to this helper are reachable; there is no
// catch-all, so /v1/ask* (LLM cost), /health and any future backend route stay private until someone
// adds a route file on purpose. GET only. Path parameters are validated or encoded before they are
// placed in the backend URL.
const BACKEND_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export async function proxyGet(backendPath: string, search = ""): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(`${BACKEND_URL}${backendPath}${search}`);
  } catch {
    return Response.json({ detail: "upstream unavailable" }, { status: 502 });
  }
  try {
    return Response.json(await res.json(), { status: res.status });
  } catch {
    return Response.json({ detail: "upstream returned a non-JSON response" }, { status: 502 });
  }
}

/** A positive integer id from the URL, or null if it is anything else. */
export function intParam(value: string): string | null {
  return /^[0-9]{1,12}$/.test(value) ? value : null;
}

export function badRequest(detail: string): Response {
  return Response.json({ detail }, { status: 400 });
}
