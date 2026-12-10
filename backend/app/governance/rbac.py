"""Role-based access control.

Permissions are ``resource:action`` strings. A grant of ``resource:*`` (or ``*``) matches
any action on that resource. API keys bypass roles and carry explicit scopes instead.
"""

from __future__ import annotations

from collections.abc import Iterable

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": {"*"},
    "admin": {
        "agent:*",
        "tool:*",
        "kb:*",
        "eval:*",
        "trace:read",
        "cost:read",
        "behavior:*",
        "admin:*",
        "sre:*",
    },
    "developer": {
        "agent:*",
        "tool:*",
        "kb:*",
        "eval:run",
        "eval:read",
        "trace:read",
        "behavior:read",
        "behavior:write",
        "sre:read",
        "sre:diagnose",
    },
    "viewer": {
        "agent:read",
        "tool:read",
        "kb:read",
        "eval:read",
        "trace:read",
        "behavior:read",
        "sre:read",
    },
}


def permissions_for_role(role: str) -> set[str]:
    return ROLE_PERMISSIONS.get(role, set())


def _grant_matches(grant: str, required: str) -> bool:
    if grant == "*" or grant == required:
        return True
    if grant.endswith(":*"):
        return required.startswith(grant[:-1])  # "tool:*" matches "tool:invoke"
    return False


def has_permission(grants: Iterable[str], required: str) -> bool:
    """Return True if any grant satisfies the required ``resource:action`` permission."""
    return any(_grant_matches(grant, required) for grant in grants)
