"""Single-operator API access for deployments and optional local protection."""

from secrets import compare_digest

from fastapi import Depends, HTTPException, Request, status

from app.config import Settings, get_settings


async def require_api_access(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> None:
    # Health probes carry no credentials. All application data and controls are protected.
    if request.url.path == "/health":
        return
    expected = settings.nancy_api_token.get_secret_value() if settings.nancy_api_token else ""
    if not expected:
        # Production Settings rejects this configuration before the app can start.
        return
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(token.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid operator API token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
