"""Fork-owned session-routing seam for local plugins.

Zhaan's Shared Update and the AgentMail interface (Personal OS
``hermes-plugins/agentmail-interface``) need a few session-routing operations
that upstream's storage interface no longer carries on the
``hermes_state.SessionDB`` compatibility wrapper. Local plugins call these
functions instead of those SessionDB methods, so an upstream storage change is
ported here once, in the merge that brings it, and callers stay unchanged.

Only the non-carried operations live here. Carried SessionDB methods
(create/end/reopen/get/resolve/append/close) stay at their call sites until
the compatibility wrapper itself is retired.

Backends, in order:

1. A v1 storage-interface handle (``persistence_assembly.open_persistence``),
   recognised by its ``routing`` and ``sessions`` repositories: used directly.
2. A store that still has the legacy method (older fork ``SessionDB``, test
   doubles): delegated to unchanged.
3. Upstream's ``hermes_state.SessionDB`` compatibility wrapper: the operation
   runs on a storage-interface handle for the same profile scope.

Anything else raises ``SessionRoutingNotPorted`` naming the operation, instead
of an AttributeError deep in a caller or a silent behaviour change. Porting
notes are in the Personal OS review
``projects/req-20261120-003-*/review-v1.0.0-20261210.md``.
"""

from __future__ import annotations

import contextlib
from typing import Any, Optional

__all__ = [
    "SessionRoutingNotPorted",
    "compression_tip",
    "find_peer_session",
    "find_session_by_origin",
    "reset_session",
    "stamp_peer",
]


class SessionRoutingNotPorted(RuntimeError):
    """The session store lacks an operation this seam has not been ported to."""


def _legacy_method(db: Any, name: str):
    if _is_store(db):
        return None
    try:
        method = getattr(db, name, None)
    except Exception:  # a wrapper whose __getattr__ refuses with something other than AttributeError
        return None
    return method if callable(method) else None


def _is_store(db: Any) -> bool:
    try:
        return getattr(db, "routing", None) is not None and getattr(db, "sessions", None) is not None
    except Exception:
        return False


def _is_compat_sessiondb(db: Any) -> bool:
    return type(db).__module__ == "hermes_state" and "_target" in getattr(db, "__dict__", {})


@contextlib.contextmanager
def _store_for(db: Any, operation: str):
    """The storage-interface handle the v1 backend runs *operation* on."""
    if _is_store(db):
        yield db
        return
    if _is_compat_sessiondb(db):
        from persistence_assembly import open_persistence

        target = db.__dict__["_target"]
        if getattr(db, "read_only", False) or not hasattr(target, "profile_dir"):
            raise SessionRoutingNotPorted(
                f"local_session_routing: {operation!r} needs a writable profile store, not {target!r}")
        with open_persistence(target) as store:
            yield store
        return
    raise SessionRoutingNotPorted(
        f"local_session_routing: session store {type(db).__name__} has no {operation!r}; "
        "port local_session_routing.py to the current storage interface"
    )


def find_peer_session(
    db: Any, *, source: str, session_key: Optional[str], user_id: Optional[str] = None,
    chat_id: Optional[str] = None, chat_type: Optional[str] = None, thread_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Latest recoverable session row for a routing peer (dict with ``id``, ``started_at``...), or None."""
    kwargs = dict(source=source, user_id=user_id, session_key=session_key,
                  chat_id=chat_id, chat_type=chat_type, thread_id=thread_id)
    legacy = _legacy_method(db, "find_latest_gateway_session_for_peer")
    if legacy is not None:
        return legacy(**kwargs)
    with _store_for(db, "find_latest_gateway_session_for_peer") as store:
        found = store.routing.latest_session_for_peer(**kwargs)
    return None if found is None else dict(found.session.as_session_row())


def stamp_peer(
    db: Any, session_id: str, *, source: str, session_key: Optional[str], user_id: Optional[str] = None,
    chat_id: Optional[str] = None, chat_type: Optional[str] = None, thread_id: Optional[str] = None,
    display_name: Optional[str] = None, origin_json: Optional[str] = None,
    include_compression_ancestors: bool = False, transport_profile: Optional[str] = None,
) -> None:
    """Record the gateway routing peer on a session row (optionally its compression ancestors)."""
    kwargs = dict(source=source, user_id=user_id, session_key=session_key,
                  chat_id=chat_id, chat_type=chat_type, thread_id=thread_id,
                  display_name=display_name, origin_json=origin_json,
                  include_compression_ancestors=include_compression_ancestors,
                  transport_profile=transport_profile)
    legacy = _legacy_method(db, "record_gateway_session_peer")
    if legacy is not None:
        legacy(session_id, **kwargs)
        return
    with _store_for(db, "record_gateway_session_peer") as store:
        store.routing.record_session_peer(session_id, **kwargs)


def compression_tip(db: Any, session_id: str) -> str:
    """Live tip of a compression chain; the input id when there is no continuation."""
    legacy = _legacy_method(db, "get_compression_tip")
    if legacy is not None:
        return legacy(session_id) or session_id
    with _store_for(db, "get_compression_tip") as store:
        return str(store.lineage.tip(session_id) or session_id)


def find_session_by_origin(
    db: Any, *, platform: str, chat_id: str, thread_id: Optional[str] = None, user_id: Optional[str] = None,
) -> Optional[str]:
    """Newest open keyed session id for a platform origin, or None."""
    kwargs = dict(platform=platform, chat_id=chat_id, thread_id=thread_id, user_id=user_id)
    legacy = _legacy_method(db, "find_session_by_origin")
    if legacy is not None:
        return legacy(**kwargs)
    with _store_for(db, "find_session_by_origin") as store:
        found = store.routing.session_for_origin(**kwargs)
    return None if found is None else str(found)


def reset_session(db: Any, session_id: str, reason: str) -> bool:
    """End a session as an intentional reset boundary (fences peer recovery behind it)."""
    legacy = _legacy_method(db, "promote_to_session_reset")
    if legacy is not None:
        return bool(legacy(session_id, reason))
    with _store_for(db, "promote_to_session_reset") as store:
        return bool(store.sessions.promote_to_reset(session_id, reason))
