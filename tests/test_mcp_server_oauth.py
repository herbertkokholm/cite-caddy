"""Integration test for app/mcp_server.py's HTTP-mode wiring: the real
MCPServer app, the real mcp SDK OAuth routes (/register, /authorize,
/token), and this project's own /login routes and CiteCaddyOAuthProvider,
all together -- confirming the plumbing is correct, not re-testing the SDK
or the provider's internals (covered in test_oauth_provider.py).

app/mcp_server.py builds its MCPServer instance and OAuth provider at import
time from env vars, so this module is imported fresh (via importlib, after
clearing sys.modules) under test-specific env vars -- other test modules
import it without $PORT set, for the stdio-mode tool tests.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import secrets
import sys

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient


def _code_verifier_and_challenge() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge


class _FakeZotero:
    """Stands in for pyzotero.zotero.Zotero for these HTTP-level tests --
    key_info() succeeds for "valid-key" and raises for anything else, so
    /login's live Zotero credential check can be exercised without a real
    network call. See app/oauth_provider.py's complete_login."""

    def __init__(self, library_id, library_type, api_key) -> None:
        self.library_id = library_id
        self.library_type = library_type
        self.api_key = api_key

    def key_info(self):
        if self.api_key != "valid-key":
            raise RuntimeError("invalid key")
        return {"userID": 1, "access": {}}


@pytest.fixture
def http_mcp_server(tmp_path, monkeypatch):
    monkeypatch.setenv("PORT", "8199")
    monkeypatch.delenv("ZOTERO_LIBRARY_ID", raising=False)
    monkeypatch.delenv("ZOTERO_API_KEY", raising=False)
    monkeypatch.setenv("MCP_TOKEN_STORE_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://example.test")
    monkeypatch.setenv("MCP_DATA_DIR", str(tmp_path))

    sys.modules.pop("app.mcp_server", None)
    module = importlib.import_module("app.mcp_server")
    # app.metrics is a long-lived module (re-importing app.mcp_server above
    # reuses the same one -- see its reset() docstring), so tests get a
    # clean slate explicitly instead of relying on a fresh import.
    module.metrics.reset()

    import app.oauth_provider as oauth_provider_mod

    monkeypatch.setattr(oauth_provider_mod.zotero, "Zotero", _FakeZotero)

    yield module
    sys.modules.pop("app.mcp_server", None)


@pytest.fixture
def client(http_mcp_server) -> TestClient:
    # The streamable-http session manager needs its lifespan (task group)
    # started, which only happens when TestClient is used as a context
    # manager -- a bare TestClient(app) skips startup/shutdown entirely.
    with TestClient(http_mcp_server.mcp.streamable_http_app()) as test_client:
        yield test_client


def _register_client(client: TestClient) -> dict:
    resp = client.post(
        "/register",
        json={
            "redirect_uris": ["https://claude.example/callback"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _login_page_response(client: TestClient):
    client_info = _register_client(client)
    _, challenge = _code_verifier_and_challenge()
    authorize_resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.example/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz",
        },
        follow_redirects=False,
    )
    return client.get(authorize_resp.headers["location"])


def test_healthz_is_public(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200


def test_mcp_endpoint_requires_bearer_token(client):
    resp = client.get("/mcp")
    assert resp.status_code == 401


def test_dynamic_client_registration(client):
    info = _register_client(client)
    assert info["client_id"]
    assert info["redirect_uris"] == ["https://claude.example/callback"]


def test_authorize_redirects_to_login_form(client):
    client_info = _register_client(client)
    _, challenge = _code_verifier_and_challenge()

    resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.example/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["location"].startswith("/login?login_id=")

    login_page = client.get(resp.headers["location"])
    assert login_page.status_code == 200
    assert "Sign in" in login_page.text


def test_authorize_without_prior_registration_still_works(client):
    """Reproduces the bug seen with Claude Desktop/claude.ai: it hit
    /authorize with a self-chosen client_id and no prior POST /register,
    getting "Client ID '...' not found". The server now auto-provisions
    unregistered client_ids instead of rejecting them (see
    app.oauth_provider._FlexibleClientInformation)."""
    _, challenge = _code_verifier_and_challenge()

    resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": "some-unregistered-client-id",
            "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["location"].startswith("/login?login_id=")


def test_login_invalid_zotero_key_shows_error(client):
    client_info = _register_client(client)
    _, challenge = _code_verifier_and_challenge()
    authorize_resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.example/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    login_id = authorize_resp.headers["location"].split("login_id=")[1]

    resp = client.post(
        "/login",
        data={
            "login_id": login_id,
            "library_id": "123",
            "library_type": "user",
            "api_key": "wrong-key",
        },
    )
    assert resp.status_code == 401
    assert "Could not verify" in resp.text


def test_full_oauth_flow_yields_working_bearer_token(client):
    client_info = _register_client(client)
    verifier, challenge = _code_verifier_and_challenge()

    authorize_resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.example/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "abc123",
        },
        follow_redirects=False,
    )
    login_id = authorize_resp.headers["location"].split("login_id=")[1]

    login_resp = client.post(
        "/login",
        data={
            "login_id": login_id,
            "library_id": "123",
            "library_type": "user",
            "api_key": "valid-key",
        },
        follow_redirects=False,
    )
    assert login_resp.status_code == 302
    redirect_location = login_resp.headers["location"]
    assert redirect_location.startswith("https://claude.example/callback")
    assert "state=abc123" in redirect_location

    from urllib.parse import parse_qs, urlparse

    qs = parse_qs(urlparse(redirect_location).query)
    # RFC 9207: `iss` must exactly match the advertised issuer.
    issuer = client.get("/.well-known/oauth-authorization-server").json()["issuer"]
    assert qs["iss"] == [issuer]
    code = qs["code"][0]

    token_resp = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "https://claude.example/callback",
            "client_id": client_info["client_id"],
            "code_verifier": verifier,
        },
    )
    assert token_resp.status_code == 200, token_resp.text
    access_token = token_resp.json()["access_token"]

    mcp_resp = client.get("/mcp", headers={"Authorization": f"Bearer {access_token}"})
    # Not 401 -- the token authenticated; 406 is MCPServer's own response to a
    # plain GET without the streamable-http Accept headers, expected here.
    assert mcp_resp.status_code != 401


# ---- RFC 9207 iss (see app/oauth_provider.py's enable_rfc9207_iss) --------


def test_metadata_advertises_iss_parameter_support(client):
    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["authorization_response_iss_parameter_supported"] is True


def test_authorize_error_redirect_carries_iss(client):
    # Advertising the flag obliges `iss` on error responses too (RFC 9207
    # §2); these redirects are built by the SDK's AuthorizationHandler.
    client_info = _register_client(client)
    resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.example/callback",
            # no code_challenge -> invalid_request, redirected to the client
            "state": "err1",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("https://claude.example/callback")

    from urllib.parse import parse_qs, urlparse

    qs = parse_qs(urlparse(location).query)
    assert qs["error"] == ["invalid_request"]
    assert qs["state"] == ["err1"]
    issuer = client.get("/.well-known/oauth-authorization-server").json()["issuer"]
    assert qs["iss"] == [issuer]


def test_enable_rfc9207_iss_does_not_stack_wrappers(http_mcp_server):
    # Each test re-imports app.mcp_server, which re-runs enable_rfc9207_iss;
    # the wrappers must always sit directly on the SDK originals.
    import mcp.server.auth.handlers.authorize as sdk_authorize
    import mcp.server.auth.routes as sdk_routes

    from app.oauth_provider import enable_rfc9207_iss

    enable_rfc9207_iss("https://example.test")
    enable_rfc9207_iss("https://example.test")
    for fn in (sdk_routes.build_metadata, sdk_authorize.construct_redirect_uri):
        assert not hasattr(fn.__wrapped__, "__wrapped__")


# ---- /status ----------------------------------------------------------


def test_status_is_public(client):
    resp = client.get("/status")
    assert resp.status_code == 200


def test_status_baseline_shape_before_any_activity(client):
    body = client.get("/status").json()
    assert body["tenants"] == 0
    assert body["tool_calls"] == {}
    assert body["tool_errors"] == {}
    assert body["tool_calls_by_elicitation"] == {}
    assert body["tool_calls_by_protocol"] == {}
    assert body["uptime_seconds"] >= 0
    assert body["version"]


def test_status_reports_onboarded_tenant_count(http_mcp_server, client):
    http_mcp_server._token_store.put_tenant(
        "123", {"library_id": "123", "library_type": "user", "api_key": "s3cr3t"}
    )

    assert client.get("/status").json()["tenants"] == 1


# ---- /.well-known/mcp/server-card.json -----------------------------------


def test_server_card_is_public(client):
    resp = client.get("/.well-known/mcp/server-card.json")
    assert resp.status_code == 200


def test_server_card_shape(client):
    body = client.get("/.well-known/mcp/server-card.json").json()

    assert body["serverInfo"]["name"] == "Cite Caddy"
    assert body["serverInfo"]["version"]
    assert body["serverInfo"]["description"]
    assert body["authentication"] == {"required": True, "schemes": ["oauth2"]}
    assert body["resources"] == []
    assert body["prompts"] == []

    tool_names = {t["name"] for t in body["tools"]}
    assert "search_items" in tool_names
    assert "update_publication_status" in tool_names
    assert "export_bibliography" in tool_names
    assert len(body["tools"]) == 39


def test_server_card_omits_homepage_and_icon_when_website_url_unset(client):
    # http_mcp_server (via the client fixture) doesn't set MCP_WEBSITE_URL.
    body = client.get("/.well-known/mcp/server-card.json").json()
    assert "homepage" not in body["serverInfo"]
    assert "icon" not in body["serverInfo"]


def test_server_card_includes_homepage_and_icon_when_website_url_configured(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PORT", "8199")
    monkeypatch.delenv("ZOTERO_LIBRARY_ID", raising=False)
    monkeypatch.delenv("ZOTERO_API_KEY", raising=False)
    monkeypatch.setenv("MCP_TOKEN_STORE_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://example.test")
    monkeypatch.setenv("MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCP_WEBSITE_URL", "https://example.test/site/")

    sys.modules.pop("app.mcp_server", None)
    module = importlib.import_module("app.mcp_server")
    module.metrics.reset()

    import app.oauth_provider as oauth_provider_mod

    monkeypatch.setattr(oauth_provider_mod.zotero, "Zotero", _FakeZotero)

    try:
        with TestClient(module.mcp.streamable_http_app()) as test_client:
            body = test_client.get("/.well-known/mcp/server-card.json").json()
    finally:
        sys.modules.pop("app.mcp_server", None)

    assert body["serverInfo"]["homepage"] == "https://example.test/site/"
    assert body["serverInfo"]["icon"] == "https://example.test/site/icons/icon.svg"


def test_server_card_tool_entries_have_no_multi_paragraph_descriptions(client):
    body = client.get("/.well-known/mcp/server-card.json").json()

    search_items = next(t for t in body["tools"] if t["name"] == "search_items")
    assert search_items["description"] == "Search the Zotero library. Read-only."
    assert "\n" not in search_items["description"]
    assert "inputSchema" in search_items
    assert search_items["inputSchema"]["type"] == "object"


def test_server_card_tool_entries_include_output_schema_and_annotations(client):
    body = client.get("/.well-known/mcp/server-card.json").json()

    search_items = next(t for t in body["tools"] if t["name"] == "search_items")
    assert search_items["outputSchema"]
    assert search_items["annotations"]["readOnlyHint"] is True

    delete_item = next(
        t for t in body["tools"] if t["name"] == "delete_item_permanently"
    )
    assert delete_item["annotations"]["destructiveHint"] is True


def test_server_card_omits_absent_fields_instead_of_emitting_null(client):
    body = client.get("/.well-known/mcp/server-card.json").json()

    get_item = next(t for t in body["tools"] if t["name"] == "get_item")
    assert "outputSchema" not in get_item
    assert "destructiveHint" not in get_item["annotations"]
    assert "idempotentHint" not in get_item["annotations"]


# ---- tools/call tracking middleware ------------------------------------


def _tool_call_ctx(name: str):
    from mcp.server.context import ServerRequestContext

    return ServerRequestContext(
        session=None,
        lifespan_context={},
        protocol_version="2026-07-28",
        method="tools/call",
        params={"name": name},
    )


def test_track_tool_call_is_registered_on_the_server(http_mcp_server):
    assert http_mcp_server._track_tool_call in http_mcp_server.mcp.middleware


async def test_track_tool_call_counts_success(http_mcp_server):
    async def call_next(ctx):
        return {"ok": True}

    await http_mcp_server._track_tool_call(_tool_call_ctx("search_items"), call_next)

    assert http_mcp_server.metrics.tool_calls["search_items"] == 1
    assert http_mcp_server.metrics.tool_errors["search_items"] == 0


async def test_track_tool_call_counts_error_and_reraises(http_mcp_server):
    async def call_next(ctx):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await http_mcp_server._track_tool_call(_tool_call_ctx("add_tags"), call_next)

    assert http_mcp_server.metrics.tool_calls["add_tags"] == 1
    assert http_mcp_server.metrics.tool_errors["add_tags"] == 1


async def test_track_tool_call_ignores_non_tool_methods(http_mcp_server):
    from mcp.server.context import ServerRequestContext

    seen = []

    async def call_next(ctx):
        seen.append(ctx.method)

    ctx = ServerRequestContext(
        session=None,
        lifespan_context={},
        protocol_version="2026-07-28",
        method="initialize",
        params=None,
    )
    await http_mcp_server._track_tool_call(ctx, call_next)

    assert seen == ["initialize"]
    assert sum(http_mcp_server.metrics.tool_calls.values()) == 0


async def test_status_reflects_tracked_tool_calls(http_mcp_server, client):
    async def call_next(ctx):
        return {"ok": True}

    await http_mcp_server._track_tool_call(_tool_call_ctx("search_items"), call_next)
    await http_mcp_server._track_tool_call(_tool_call_ctx("search_items"), call_next)

    body = client.get("/status").json()
    assert body["tool_calls"] == {"search_items": 2}
    assert body["tool_errors"] == {}


class _FakeSession:
    def __init__(self, capabilities, client_info=None):
        from mcp_types import InitializeRequestParams

        self.client_capabilities = capabilities
        self.client_params = (
            InitializeRequestParams(
                protocol_version="2025-06-18",
                capabilities=capabilities,
                client_info=client_info,
            )
            if client_info is not None
            else None
        )


def _ctx_with_session(session, protocol="2026-07-28"):
    from mcp.server.context import ServerRequestContext

    return ServerRequestContext(
        session=session,
        lifespan_context={},
        protocol_version=protocol,
        method="tools/call",
        params={"name": "delete_tag"},
    )


async def test_track_tool_call_counts_client_elicitation_and_protocol(
    http_mcp_server, client, caplog
):
    from mcp_types import ClientCapabilities, ElicitationCapability, Implementation

    async def call_next(ctx):
        return {"ok": True}

    form = ClientCapabilities(elicitation=ElicitationCapability())
    none = ClientCapabilities()
    info = Implementation(name="test-client", version="1.2.3")
    track = http_mcp_server._track_tool_call

    with caplog.at_level("INFO", logger="cite_caddy.clients"):
        await track(_ctx_with_session(_FakeSession(form, info)), call_next)
        await track(_ctx_with_session(_FakeSession(form, info)), call_next)
        await track(_ctx_with_session(_FakeSession(none), "2025-06-18"), call_next)
        await track(_tool_call_ctx("search_items"), call_next)  # no session

    body = client.get("/status").json()
    assert body["tool_calls_by_elicitation"] == {"form": 2, "none": 1, "unknown": 1}
    assert body["tool_calls_by_protocol"] == {"2026-07-28": 3, "2025-06-18": 1}
    # Client identity goes to logs only, once per distinct shape.
    assert "test-client" not in json.dumps(body)
    seen = [r.getMessage() for r in caplog.records if "test-client" in r.getMessage()]
    assert len(seen) == 1
    assert "elicitation=form" in seen[0]


async def test_record_client_shape_never_breaks_a_tool_call(http_mcp_server):
    class _Broken:
        @property
        def client_capabilities(self):
            raise RuntimeError("boom")

    async def call_next(ctx):
        return {"ok": True}

    result = await http_mcp_server._track_tool_call(
        _ctx_with_session(_Broken()), call_next
    )
    assert result == {"ok": True}
    assert http_mcp_server.metrics.tool_calls["delete_tag"] == 1


# ---- /status.html -------------------------------------------------------


def test_status_html_is_public(client):
    resp = client.get("/status.html")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]


def test_status_html_shows_name_table_and_no_icon_by_default(client):
    body = client.get("/status.html").text
    assert "Cite Caddy" in body
    assert "<table>" in body
    assert "icon.svg" not in body


def test_status_html_shows_placeholder_before_any_activity(client):
    assert "No tool calls yet." in client.get("/status.html").text


def test_status_html_shows_icon_when_website_url_configured(
    http_mcp_server, client, monkeypatch
):
    monkeypatch.setattr(http_mcp_server, "_WEBSITE_URL", "https://example.test/")

    body = client.get("/status.html").text

    assert '<img src="https://example.test/icons/icon.svg"' in body


async def test_status_html_lists_tracked_tool_calls(http_mcp_server, client):
    async def call_next(ctx):
        return {"ok": True}

    await http_mcp_server._track_tool_call(_tool_call_ctx("search_items"), call_next)

    body = client.get("/status.html").text

    assert "search_items" in body
    assert "No tool calls yet." not in body


# ---- login page icon -----------------------------------------------------


def test_login_page_omits_icon_by_default(client):
    assert "icon.svg" not in _login_page_response(client).text


def test_login_page_shows_icon_when_website_url_configured(
    http_mcp_server, client, monkeypatch
):
    monkeypatch.setattr(http_mcp_server, "_WEBSITE_URL", "https://example.test/")

    body = _login_page_response(client).text

    assert '<img src="https://example.test/icons/icon.svg"' in body


# ---- login page: who's asking ---------------------------------------------
# DCR is open and unregistered client_ids are auto-provisioned, so anyone
# can point an /authorize link at an arbitrary redirect_uri. The login page
# must name where the authorization code is going so the user can spot it.


def _login_id_for(
    client: TestClient, redirect_uri: str, client_name: str | None = None
) -> str:
    registration: dict = {
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": "none",
    }
    if client_name is not None:
        registration["client_name"] = client_name
    resp = client.post("/register", json=registration)
    assert resp.status_code == 201, resp.text
    _, challenge = _code_verifier_and_challenge()
    authorize_resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": resp.json()["client_id"],
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    return authorize_resp.headers["location"].split("login_id=")[1]


def test_login_page_shows_redirect_destination_host(client):
    login_id = _login_id_for(client, "https://attacker-alpha.example.com/cb")

    body = client.get(f"/login?login_id={login_id}").text

    assert '<strong class="destination">attacker-alpha.example.com</strong>' in body
    assert "/cb" not in body


def test_login_page_shows_custom_scheme_destination(client):
    login_id = _login_id_for(client, "cursor://anysphere.cursor-retrieval/oauth")

    body = client.get(f"/login?login_id={login_id}").text

    assert "cursor://anysphere.cursor-retrieval" in body


def test_login_page_shows_destination_for_auto_provisioned_client(client):
    _, challenge = _code_verifier_and_challenge()
    authorize_resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": "some-unregistered-client-id",
            "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )

    body = client.get(authorize_resp.headers["location"]).text

    assert '<strong class="destination">claude.ai</strong>' in body
    assert "Requested by" not in body


def test_login_page_shows_client_name_as_unverified_and_escaped(client):
    login_id = _login_id_for(
        client, "https://claude.example/callback", client_name="<b>Claude</b>"
    )

    body = client.get(f"/login?login_id={login_id}").text

    assert "Requested by <strong>&lt;b&gt;Claude&lt;/b&gt;</strong>" in body
    assert "not verified" in body


def test_login_error_page_still_shows_redirect_destination(client):
    login_id = _login_id_for(client, "https://attacker-alpha.example.com/cb")

    resp = client.post(
        "/login",
        data={
            "login_id": login_id,
            "library_id": "123",
            "library_type": "user",
            "api_key": "wrong-key",
        },
    )

    assert resp.status_code == 401
    assert "attacker-alpha.example.com" in resp.text


# ---- RFC 8707 resource binding (validate_token_resource=True) ---------


def test_validate_token_resource_is_enabled(http_mcp_server):
    auth = http_mcp_server.mcp.settings.auth
    assert auth.validate_token_resource is True
    assert str(auth.resource_server_url) == "https://example.test/mcp"


def _bearer_token_for(client: TestClient, resource: str | None) -> str:
    from urllib.parse import parse_qs, urlparse

    client_info = _register_client(client)
    verifier, challenge = _code_verifier_and_challenge()
    params = {
        "response_type": "code",
        "client_id": client_info["client_id"],
        "redirect_uri": "https://claude.example/callback",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "abc123",
    }
    if resource is not None:
        params["resource"] = resource
    authorize_resp = client.get("/authorize", params=params, follow_redirects=False)
    login_id = authorize_resp.headers["location"].split("login_id=")[1]
    login_resp = client.post(
        "/login",
        data={
            "login_id": login_id,
            "library_id": "123",
            "library_type": "user",
            "api_key": "valid-key",
        },
        follow_redirects=False,
    )
    code = parse_qs(urlparse(login_resp.headers["location"]).query)["code"][0]
    token_resp = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "https://claude.example/callback",
            "client_id": client_info["client_id"],
            "code_verifier": verifier,
        },
    )
    assert token_resp.status_code == 200, token_resp.text
    return token_resp.json()["access_token"]


@pytest.mark.parametrize(
    "resource", ["https://example.test/mcp", "https://example.test/mcp/", None]
)
def test_token_for_this_resource_or_none_authenticates(client, resource):
    token = _bearer_token_for(client, resource)
    resp = client.get("/mcp", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code != 401


def test_authorize_with_foreign_resource_redirects_with_invalid_target(client):
    client_info = _register_client(client)
    _, challenge = _code_verifier_and_challenge()
    resp = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_info["client_id"],
            "redirect_uri": "https://claude.example/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "abc123",
            "resource": "https://other.example/mcp",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("https://claude.example/callback")
    assert "error=invalid_target" in location


def _store_access_token(module, token: str, resource: str | None) -> None:
    import time

    from mcp.server.auth.provider import AccessToken

    module._token_store.put(
        "access_tokens",
        token,
        AccessToken(
            token=token,
            client_id="client-1",
            scopes=[],
            expires_at=int(time.time()) + 600,
            resource=resource,
            subject="123",
        ).model_dump(mode="json"),
    )


def test_legacy_token_without_resource_still_authenticates(http_mcp_server, client):
    _store_access_token(http_mcp_server, "legacy-token", None)
    resp = client.get("/mcp", headers={"Authorization": "Bearer legacy-token"})
    assert resp.status_code != 401


def test_token_bound_to_foreign_resource_is_rejected(http_mcp_server, client):
    _store_access_token(http_mcp_server, "foreign-token", "https://other.example/mcp")
    resp = client.get("/mcp", headers={"Authorization": "Bearer foreign-token"})
    assert resp.status_code == 401
