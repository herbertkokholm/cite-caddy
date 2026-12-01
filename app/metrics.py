"""In-process, aggregate counters backing app/mcp_server.py's `/status`
endpoint: process uptime plus per-tool call/error counts.

Deliberately in-memory only (reset on restart/redeploy, and never
persisted) -- this is a lightweight "is it up and roughly how busy is
it" signal, not a metrics/analytics system. Deliberately has no
per-tenant or per-Zotero-library breakdown, only per-tool-name, so
`/status` can stay unauthenticated without leaking who is using the
server or how much: see README's "Monitoring" section.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

START_TIME = time.time()
tool_calls: Counter[str] = Counter()
tool_errors: Counter[str] = Counter()
# Per-`tools/call` breakdowns by what the calling client declared, not who
# it is: which elicitation modes it supports ("form", "url", "form+url",
# "none", or "unknown" when it declared no capabilities at all) and which
# protocol version it speaks. Counted per call rather than per
# `initialize` because 2026-07-28 clients send no handshake -- their
# capabilities ride every request's envelope instead.
tool_calls_by_elicitation: Counter[str] = Counter()
tool_calls_by_protocol: Counter[str] = Counter()

# (client name, version, protocol, elicitation) combos already logged, so
# each distinct client shape is logged once per process, not per call.
# Capped so a client sending random names can't grow it without bound.
_SEEN_CLIENTS_MAX = 256
_seen_clients: set[tuple[str, str, str, str]] = set()


def uptime_seconds() -> int:
    return int(time.time() - START_TIME)


def elicitation_modes(capabilities: Any) -> str:
    """Summarizes a `ClientCapabilities` as the elicitation modes it
    declares. An empty `elicitation: {}` object means form mode: that's
    how pre-2025-11-25 clients declared it, before modes existed."""
    if capabilities is None:
        return "unknown"
    elicitation = getattr(capabilities, "elicitation", None)
    if elicitation is None:
        return "none"
    modes = [m for m in ("form", "url") if getattr(elicitation, m, None) is not None]
    return "+".join(modes) if modes else "form"


def first_sighting(name: str, version: str, protocol: str, elicitation: str) -> bool:
    """True the first time this client shape is seen (while under the
    cap), so the caller logs each shape once."""
    key = (name, version, protocol, elicitation)
    if key in _seen_clients or len(_seen_clients) >= _SEEN_CLIENTS_MAX:
        return False
    _seen_clients.add(key)
    return True


def reset() -> None:
    """Test-only: clears all counters. Only needed by tests -- the
    counters otherwise live for the whole process lifetime, and
    `sys.modules` tricks don't actually get a fresh module here (the
    `app` package keeps its own `metrics` attribute alive across a pop/
    reimport of `app.mcp_server`), so tests reset explicitly instead."""
    tool_calls.clear()
    tool_errors.clear()
    tool_calls_by_elicitation.clear()
    tool_calls_by_protocol.clear()
    _seen_clients.clear()
