"""Optional API-key Role-Based Access Control (RBAC) for contested C2 endpoints."""

import hmac
from collections.abc import Callable

from fastapi import HTTPException, Request, status

VALID_ROLES = frozenset({"observer", "operator", "ew_sim", "admin"})


def parse_api_keys(raw: str | None) -> dict[str, str]:
    """Parse ``key:role,key2:role2`` config string into a key->role mapping."""
    if not raw or not raw.strip():
        return {}
    mapping: dict[str, str] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item or ":" not in item:
            continue
        key, role = item.rsplit(":", 1)
        key = key.strip()
        role = role.strip().lower()
        if key and role in VALID_ROLES:
            mapping[key] = role
    return mapping


def _resolve_role(api_key: str, key_map: dict[str, str]) -> str | None:
    for configured_key, role in key_map.items():
        if hmac.compare_digest(api_key, configured_key):
            return role
    return None


def require_role(*allowed_roles: str) -> Callable[[Request], None]:
    """FastAPI dependency enforcing RBAC when ``C2_API_KEYS`` is configured.

    When ``C2_API_KEYS`` is empty (default local demo mode), requests are allowed
    unauthenticated. When configured, callers must supply ``X-API-Key`` mapped to
    an allowed role (or ``admin``).
    """
    allowed = set(allowed_roles) | {"admin"}

    def _dependency(request: Request) -> None:
        key_map: dict[str, str] = getattr(request.app.state, "api_keys", {})
        if not key_map:
            return
        provided = request.headers.get("X-API-Key", "")
        if not provided:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing X-API-Key header",
            )
        role = _resolve_role(provided, key_map)
        if role is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid API key",
            )
        if role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{role}' is not permitted for this operation",
            )

    return _dependency
