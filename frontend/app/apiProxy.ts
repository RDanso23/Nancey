export async function proxyApiRequest(request: Request, path: string[]): Promise<Response> {
  // The destination comes only from server configuration, never from the request.
  if (path.some((segment) => !segment || segment === "." || segment === ".." || /[\\/]/.test(segment))) {
    return Response.json({ detail: "Invalid API path" }, { status: 400 });
  }
  const base = (process.env.API_BASE_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
  const target = new URL(`${base}/api/${path.map(encodeURIComponent).join("/")}`);
  target.search = new URL(request.url).search;
  const headers = new Headers();
  for (const name of ["accept", "content-type", "authorization"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  try {
    const response = await fetch(target, {
      method: request.method,
      headers,
      body: ["GET", "HEAD"].includes(request.method) ? undefined : await request.arrayBuffer(),
      cache: "no-store",
      redirect: "manual",
      signal: request.signal
    });
    const responseHeaders = new Headers({ "Cache-Control": "no-store" });
    for (const name of ["content-type", "www-authenticate", "retry-after"]) {
      const value = response.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    return new Response(response.body, { status: response.status, headers: responseHeaders });
  } catch {
    return Response.json(
      { detail: "Nancy's API is unavailable. Check that the backend is running and API_BASE_URL is configured." },
      { status: 502, headers: { "Cache-Control": "no-store" } }
    );
  }
}
