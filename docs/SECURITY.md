# Security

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
