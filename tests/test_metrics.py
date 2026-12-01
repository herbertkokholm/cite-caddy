"""Unit tests for app/metrics.py's counters -- app/mcp_server.py's `/status`
wiring (middleware + endpoint) is covered separately in
test_mcp_server_oauth.py, against the real HTTP app.
"""

import time

from app import metrics


def test_uptime_seconds_counts_up_from_import_time(monkeypatch):
    monkeypatch.setattr(metrics, "START_TIME", time.time() - 5)
    assert metrics.uptime_seconds() >= 5


def test_tool_calls_and_errors_are_independent_counters():
    metrics.reset()

    metrics.tool_calls["search_items"] += 1
    metrics.tool_calls["search_items"] += 1
    metrics.tool_errors["search_items"] += 1

    assert metrics.tool_calls["search_items"] == 2
    assert metrics.tool_errors["search_items"] == 1
    assert metrics.tool_calls["add_tags"] == 0


def test_elicitation_modes():
    from mcp_types import ClientCapabilities, ElicitationCapability

    assert metrics.elicitation_modes(None) == "unknown"
    assert metrics.elicitation_modes(ClientCapabilities()) == "none"
    # Empty object = form mode (pre-2025-11-25 clients).
    assert (
        metrics.elicitation_modes(
            ClientCapabilities(elicitation=ElicitationCapability())
        )
        == "form"
    )
    both = ClientCapabilities.model_validate({"elicitation": {"form": {}, "url": {}}})
    assert metrics.elicitation_modes(both) == "form+url"
    url = ClientCapabilities.model_validate({"elicitation": {"url": {}}})
    assert metrics.elicitation_modes(url) == "url"


def test_first_sighting_dedups_and_is_capped(monkeypatch):
    metrics.reset()
    assert metrics.first_sighting("a", "1", "p", "form") is True
    assert metrics.first_sighting("a", "1", "p", "form") is False
    monkeypatch.setattr(metrics, "_SEEN_CLIENTS_MAX", 1)
    assert metrics.first_sighting("b", "1", "p", "form") is False
