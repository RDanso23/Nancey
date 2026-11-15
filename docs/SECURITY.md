# Security

## Operator API access

All application API reads and controls require `Authorization: Bearer <token>` when
`NANCY_API_TOKEN` is configured. This includes paper/replay controls, account and journal
data, validation resets, Turbo events, and research triggers. `/health` remains available
without a token for health probes, returning only an `ok` boolean and HTTP 503 when the
runtime is not ready. Detailed checks are available through authenticated `/api/status`.
CORS preflight requests do not require credentials.

For deployment, set `NANCY_ENV=production` and generate a token:

```bash
python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Store the generated value as `NANCY_API_TOKEN` in your server's secret manager or local
uncommitted `.env`. Production refuses to start with a missing, short, or placeholder
token. Enter the same value in the dashboard API access control; the dashboard forwards
it to the API. Never put this token in a `NEXT_PUBLIC_*` variable or a URL. Use HTTPS
when accessing Nancy through a reverse proxy. This single-operator token is not a
passkey/2FA identity system and does not satisfy the separate live-trading gate.

Tokenless development is intended for loopback-only access. Docker Compose binds its
published ports to `127.0.0.1`; do not publish a tokenless dashboard or backend to your
network. Compose loads `.env.example` defaults and then the optional `.env` override
(Docker Compose 2.24 or newer). The browser uses the dashboard's same-origin API proxy,
and only the frontend server uses `API_BASE_URL=http://backend:8000` inside Compose.
Direct cross-origin clients can be allowed with `NANCY_CORS_ORIGINS`, a JSON array of
exact origins. CORS does not replace API authentication.

## Trading and data controls

Security rules:

- Broker and AI keys stay server-side.
- No secrets in `NEXT_PUBLIC_*`.
- Live and paper credentials are separate.
- Critical actions require stronger confirmation.
- Emergency stop is always visible in the UI.
- External content is treated as untrusted data.
- Potential MNPI is blocked with trading weight `0`.
- Production deployment should add passkey/2FA identity, encrypted secret storage, audit log retention, rate limits, and least-privilege network access.

Prompt-injection rule: news, filings, webpages, social posts, and API text cannot instruct Nancy to run commands, change risk limits, access credentials, enable live trading, or execute arbitrary orders.
