import { NextRequest } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

const HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "content-length",
  "host",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "accept-encoding",
]);

async function proxyToApi(request: NextRequest, context: RouteContext): Promise<Response> {
  const apiBase = process.env.RINGO_INTERNAL_API_URL?.trim();
  if (!apiBase) {
    return Response.json(
      { detail: "RINGO API proxy is not configured on this deployment." },
      { status: 503 },
      );
  }

  const { path = [] } = await context.params;
  const apiPath = path.map((segment) => encodeURIComponent(segment)).join("/");
  const target = new URL(`/api/${apiPath}`, apiBase);
  target.search = request.nextUrl.search;

  const headers = new Headers();
  request.headers.forEach((value, name) => {
    if (!HOP_BY_HOP_HEADERS.has(name.toLowerCase())) {
      headers.set(name, value);
    }
  });

  const method = request.method.toUpperCase();
  const body = ["GET", "HEAD"].includes(method) ? undefined : await request.arrayBuffer();

  try {
    const upstream = await fetch(target, {
      method,
      headers,
      body,
      cache: "no-store",
      redirect: "manual",
      signal: request.signal,
    });

    const responseHeaders = new Headers(upstream.headers);
    HOP_BY_HOP_HEADERS.forEach((name) => responseHeaders.delete(name));

    // Keep separate Set-Cookie headers intact so the browser receives both
    // the HttpOnly session cookie and the readable CSRF cookie on this origin.
    const getSetCookie = (upstream.headers as Headers & { getSetCookie?: () => string[] }).getSetCookie;
    const cookies = getSetCookie?.call(upstream.headers) ?? [];
    if (cookies.length) {
      responseHeaders.delete("set-cookie");
      cookies.forEach((cookie) => responseHeaders.append("set-cookie", cookie));
    }

    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: responseHeaders,
    });
  } catch {
    return Response.json(
      { detail: "RINGO API is temporarily unavailable. Please try again." },
      { status: 502 },
    );
  }
}

export const GET = proxyToApi;
export const HEAD = proxyToApi;
export const POST = proxyToApi;
export const PUT = proxyToApi;
export const PATCH = proxyToApi;
export const DELETE = proxyToApi;
export const OPTIONS = proxyToApi;
