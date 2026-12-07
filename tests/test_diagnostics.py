import ipaddress
import json
import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from apm import diagnostics
from apm.agent import create_agent
from apm.db import Database, Resource, Revision
from apm.schemas import SCHEMAS
from apm.services import snapshot

IP = "203.0.113.10"


def add(config, kind, data, name="Target", enabled=True):
    with Database(config).session() as session:
        obj = Resource(kind=kind, name=name, data=SCHEMAS[kind].model_validate(data).model_dump(), enabled=enabled)
        session.add(obj)
        session.flush()
        return obj.id


def activate(config):
    revision_id = str(uuid4())
    with Database(config).session() as session:
        session.add(Revision(id=revision_id, snapshot=snapshot(session), status="applied"))
    directory = config.data_dir / "revisions" / revision_id
    directory.mkdir()
    current = config.data_dir / "current"
    current.unlink(missing_ok=True)
    current.symlink_to(directory)
    return directory


def run(admin, resource_id=None, **changes):
    response = admin.post("/api/v1/diagnostics/ip-access", json={"ip": IP, "resource_id": resource_id, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def check_for(host, code):
    return next(check for check in host["checks"] if check["code"] == code)


def test_certificate_or_external_auth_remains_conditional_and_explains_optional_ca(admin, config):
    provider = add(config, "auth-providers", {"provider": "authentik", "url": "https://auth.example.test",
                                           "client_certificate_bypass": True})
    ca = add(config, "client-cas", {"verify": "optional", "fingerprint": "b" * 64})
    cert = add(config, "certificates", {"status": "ready", "fingerprint": "a" * 64,
                                       "expires_at": int(time.time()) + 86400})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "auth_provider_id": provider,
        "client_ca_id": ca, "tls": "certificate", "certificate_id": cert})
    activate(config)
    report = run(admin, host)["hosts"][0]
    assert check_for(report, "certificate_or_external_auth")["status"] == "conditional"
    assert check_for(report, "client_certificate")["details"]["verify"] == "optional"
    assert report["status"] == "conditional"


def test_uses_applied_snapshot_and_never_promises_access_from_saved_settings(admin, config):
    acl = add(config, "access-lists", {"rules": [{"action": "deny", "address": IP}]})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "access_ids": [acl]})
    saved = run(admin, host)
    assert saved["configuration"]["basis"] == "saved"
    assert saved["hosts"][0]["status"] == "unknown"
    assert check_for(saved["hosts"][0], "acl_rule")["status"] == "blocked"
    directory = activate(config)
    with Database(config).session() as session:
        rule = session.get(Resource, acl)
        rule.data = {**rule.data, "rules": [{"action": "allow", "address": "all"}]}
        rule.version += 1
    report = run(admin, host)
    assert report["configuration"] == {"basis": "active", "revision_id": directory.name,
                                       "pending_changes": True, "mode": "managed"}
    assert report["hosts"][0]["status"] == "blocked"
    assert "encrypted_secret" not in json.dumps(report)
    activate(config)
    assert run(admin, host)["hosts"][0]["status"] == "no_block_found"


@pytest.mark.parametrize("ip,rules,status,implicit", [
    (IP, [{"action": "deny", "address": "203.0.113.0/24"}, {"action": "allow", "address": "all"}], "blocked", False),
    (IP, [{"action": "allow", "address": IP}, {"action": "deny", "address": "all"}], "pass", False),
    (IP, [{"action": "allow", "address": "198.51.100.0/24"}], "blocked", True),
    ("2001:db8::1", [{"action": "deny", "address": "2001:db8::/32"}], "blocked", False),
    ("2001:db8::1", [{"action": "allow", "address": "10.0.0.0/8"}], "blocked", True),
])
def test_first_match_and_implicit_deny(ip, rules, status, implicit):
    obj = {"id": "acl", "name": "Ordered ACL", "data": {"rules": rules}}
    result = diagnostics.acl_checks(["acl"], {"acl": obj}, ipaddress.ip_address(ip))[0]
    assert result["status"] == status
    assert result["details"]["rule"].get("implicit", False) == implicit


@pytest.mark.parametrize("satisfy,action,users,external,expected", [
    ("all", "deny", True, False, "blocked"), ("any", "deny", True, False, "conditional"),
    ("any", "deny", False, True, "conditional"), ("any", "deny", False, False, "blocked"),
    ("any", "allow", True, False, "pass"), ("all", "allow", True, False, "pass"),
])
def test_satisfy_any_does_not_invent_a_definite_ip_block(satisfy, action, users, external, expected):
    obj = {"id": "acl", "data": {"rules": [{"action": action, "address": "all"}],
                                  "users": ["user"] if users else [], "satisfy": satisfy}}
    results = diagnostics.acl_checks(["acl"], {"acl": obj}, ipaddress.ip_address(IP), external)
    assert results[0]["status"] == expected
    assert any(result["code"] == "basic_auth" for result in results) == (users and not (satisfy == "any" and action == "allow"))


def test_path_policy_inheritance_replacement_public_and_normalization(admin, config):
    deny = add(config, "access-lists", {"rules": [{"action": "deny", "address": "all"}]})
    allow = add(config, "access-lists", {"rules": [{"action": "allow", "address": "all"}]})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "access_ids": [deny], "locations": [
        {"path": "/public", "access_mode": "public"},
        {"path": "/api", "access_mode": "replace", "access_ids": [allow]},
        {"path": "/public/private", "access_mode": "inherit"},
    ]})
    activate(config)
    assert run(admin, host)["hosts"][0]["status"] == "blocked"
    assert run(admin, host, path="/public/a")["hosts"][0]["status"] == "no_block_found"
    assert run(admin, host, path="/api/a")["hosts"][0]["status"] == "no_block_found"
    assert run(admin, host, path="/public/private/a")["hosts"][0]["status"] == "blocked"
    assert run(admin, host, path="/public/%2e%2e/private")["hosts"][0]["status"] == "blocked"
    assert check_for(run(admin, host, path="/.well-known/acme-challenge/token")["hosts"][0], "special_location")


@pytest.mark.parametrize("mode,countries,asns,country,asn,unknown,expected", [
    ("deny", ["DE"], [], "DE", 1, True, "blocked"),
    ("deny", ["DE"], [64512], "FR", 64512, True, "blocked"),
    ("deny", ["DE"], [64512], "FR", 42, True, "pass"),
    ("allow", ["DE"], [64512], "FR", 64512, True, "pass"),
    ("allow", ["DE"], [64512], "DE", 42, True, "pass"),
    ("allow", ["DE"], [64512], "FR", 42, True, "blocked"),
    ("deny", [], [], None, None, False, "blocked"),
    ("allow", [], [], None, None, True, "pass"),
])
def test_geo_country_asn_and_unknown_match_compiler(mode, countries, asns, country, asn, unknown, expected):
    data = SCHEMAS["geo-policies"](mode=mode, countries=countries, asns=asns, allow_unknown=unknown).model_dump()
    result = diagnostics.geo_check({"id": "geo", "data": data}, ipaddress.ip_address(IP),
                                   {"available": True, "country": country, "asn": asn})
    assert result["status"] == expected


@pytest.mark.parametrize("ip,expected", [("10.1.2.3", "pass"), ("::1", "pass"), ("fd00::1", "pass"),
                                         ("169.254.1.1", "unknown"), ("fe80::1", "unknown")])
def test_geo_private_exception_matches_actual_compiler_ranges(ip, expected):
    policy = {"id": "geo", "data": SCHEMAS["geo-policies"](mode="allow").model_dump()}
    assert diagnostics.geo_check(policy, ipaddress.ip_address(ip), {"available": False})["status"] == expected


def test_geo_uses_applied_version_and_missing_db_is_unknown(admin, config, monkeypatch):
    geo = add(config, "geo-policies", {"database_version": "a" * 64, "countries": ["DE"]})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "geo_policy_id": geo})
    activate(config)
    assert check_for(run(admin, host)["hosts"][0], "geo_unavailable")["status"] == "unknown"
    observed = []
    def lookup(config, version, ip):
        observed.append(version)
        return {"available": True, "country": "DE", "asn": 64512}
    monkeypatch.setattr(diagnostics, "lookup_geo", lookup)
    assert run(admin, host)["hosts"][0]["status"] == "blocked"
    assert observed == ["a" * 64]


@pytest.mark.parametrize("observe,kind,expected", [(False, "ban", "blocked"), (True, "ban", "no_block_found"),
                                                  (False, "captcha", "conditional")])
def test_crowdsec_observe_challenges_and_appsec_are_not_confused(admin, config, monkeypatch, observe, kind, expected):
    profile = add(config, "crowdsec-profiles", {"observe": observe, "appsec": False})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "crowdsec_profile_id": profile})
    activate(config)
    monkeypatch.setattr(diagnostics, "fetch_crowdsec", lambda *args: {"status": "ok", "decisions": [
        {"type": kind, "value": "203.0.113.0/24", "scope": "Range", "scenario": "http-probing"},
    ]})
    report = run(admin, host)
    assert report["hosts"][0]["status"] == expected
    assert check_for(report["hosts"][0], "crowdsec_decision")["details"]["decisions"][0]["scenario"] == "http-probing"


def test_crowdsec_failure_and_appsec_are_explicitly_unknown_or_request_dependent(admin, config, monkeypatch):
    profile = add(config, "crowdsec-profiles", {"appsec": True, "failure_action": "deny"})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "crowdsec_profile_id": profile})
    activate(config)
    monkeypatch.setattr(diagnostics, "fetch_crowdsec", lambda *args: {"status": "unavailable", "reason": "agent_unavailable"})
    result = run(admin, host)["hosts"][0]
    assert result["status"] == "unknown"
    assert check_for(result, "crowdsec_unavailable")["details"]["failure_action"] == "deny"
    assert check_for(result, "appsec_request")["status"] == "conditional"


def test_error_evidence_is_exact_historical_and_host_scoped(admin, config):
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"]})
    activate(config)
    (config.data_dir / "logs/access.log").write_text("\n".join(json.dumps({
        "ip": ip, "host": domain, "status": 403, "time": "2026-12-07T10:00:00Z",
    }) for ip, domain in [(IP, "app.example.test"), (IP + "0", "app.example.test"), (IP, "other.example.test")]))
    (config.data_dir / "logs/error.log").write_text(
        f'2026/12/07 10:00:00 [alert] 1#1: [Crowdsec] denied \'{IP}\' with \'ban\' (by AppSec), '
        f'client: {IP}, host: "app.example.test"\n'
        f'2026/12/07 10:00:01 [error] 1#1: access forbidden by rule, client: {IP}0, host: "app.example.test"\n'
    )
    result = run(admin, host)
    assert result["hosts"][0]["status"] == "no_block_found"
    assert result["logs"]["access"]["matched"] == 1
    assert result["logs"]["access"]["entries"][0]["finding"] == "http_response"
    assert result["logs"]["error"]["entries"][0]["finding"] == "appsec_denied"
    assert run(admin)["logs"]["access"]["matched"] == 2
    assert result["log_ips_masked"]


def test_ipv6_log_matching_and_unreadable_logs_are_safe(admin, config, monkeypatch):
    (config.data_dir / "logs/access.log").write_text(json.dumps({"ip": "2001:0db8:0:0:0:0:0:1", "status": 200}))
    assert run(admin, ip="2001:db8::1")["logs"]["access"]["matched"] == 1
    def fail(*args, **kwargs):
        raise PermissionError("/private/secret")
    monkeypatch.setattr(diagnostics, "query_logs", fail)
    result = run(admin)
    assert not result["logs"]["error"]["available"]
    assert "/private" not in json.dumps(result)


@pytest.mark.parametrize("payload", [{"ip": "example.com"}, {"ip": "1.2.3.4/24"}, {"ip": "fe80::1%lo0"},
                                      {"ip": IP, "path": "/a\r\nInjected: yes"}, {"ip": IP, "path": "/%00"},
                                      {"ip": IP, "url": "http://secret"}])
def test_input_rejects_non_ip_and_injection(admin, payload):
    assert admin.post("/api/v1/diagnostics/ip-access", json=payload).status_code == 422


def test_permissions_and_csrf(admin, config):
    assert admin.get("/ui/diagnostics").status_code == 200
    assert admin.get("/api/v1/diagnostics/targets").status_code == 200
    assert admin.post("/api/v1/diagnostics/ip-access", json={"ip": IP}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert admin.post("/api/v1/diagnostics/ip-access", json={"ip": IP, "resource_id": "missing"}).status_code == 404
    admin.post("/api/v1/users", json={"email": "operator@example.test", "password": "operator-password-123", "role": "operator"})
    login = admin.post("/api/v1/auth/login", json={"email": "operator@example.test", "password": "operator-password-123"})
    admin.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    assert admin.get("/ui/diagnostics").status_code == 403
    assert admin.get("/api/v1/diagnostics/targets").status_code == 403
    assert admin.post("/api/v1/diagnostics/ip-access", json={"ip": IP}).status_code == 403
    assert '/ui/diagnostics' not in admin.get("/ui/dashboard").text
    admin.cookies.clear()
    assert admin.get("/api/v1/diagnostics/targets").status_code == 401


def lapi_setup(config):
    revision_id = str(uuid4())
    directory = config.data_dir / "revisions" / revision_id
    directory.mkdir()
    (config.data_dir / "current").symlink_to(directory)
    (directory / "crowdsec.conf").write_text("API_URL=http://127.0.0.1:8080\nAPI_KEY=diagnostic-only-fake-key\n")
    return revision_id


def test_lapi_queries_from_active_sidecar_and_filters_range_decisions(config):
    revision_id = lapi_setup(config)
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=[
            {"type": "ban", "scope": "Range", "value": "203.0.113.0/24", "scenario": "http-probing", "api_key": "never-return"},
            {"type": "ban", "scope": "Ip", "value": "198.51.100.1"},
        ])
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = diagnostics.crowdsec_decisions(config, IP, revision_id, client)
    assert len(requests) == 1
    assert str(requests[0].url) == f"http://127.0.0.1:8080/v1/decisions?ip={IP}"
    assert requests[0].headers["x-api-key"] == "diagnostic-only-fake-key"
    assert result["status"] == "ok" and len(result["decisions"]) == 1
    assert "api_key" not in json.dumps(result)
    assert "never-return" not in json.dumps(result)


@pytest.mark.parametrize("failure", ["http", "timeout", "redirect", "invalid", "malformed", "oversized"])
def test_lapi_errors_never_leak_secrets_or_claim_clear(config, failure):
    revision_id = lapi_setup(config)
    def handler(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("diagnostic-only-fake-key", request=request)
        if failure == "http":
            return httpx.Response(401, text="diagnostic-only-fake-key")
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.example"})
        if failure == "invalid":
            return httpx.Response(200, text="diagnostic-only-fake-key")
        if failure == "oversized":
            return httpx.Response(200, content=b"x" * (1024**2 + 1))
        return httpx.Response(200, json={"error": "diagnostic-only-fake-key"})
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        result = diagnostics.crowdsec_decisions(config, IP, revision_id, client)
    assert result["status"] == "unavailable"
    assert "diagnostic-only-fake-key" not in json.dumps(result)


def test_agent_rejects_stale_revision_and_ip_injection(config):
    revision_id = lapi_setup(config)
    with TestClient(create_agent(config)) as agent:
        response = agent.post("/diagnostics/crowdsec", json={"ip": IP, "revision_id": str(uuid4())})
        assert response.status_code == 200 and response.json()["reason"] == "revision_changed"
        response = agent.post("/diagnostics/crowdsec", json={"ip": "bad?token=secret", "revision_id": revision_id})
        assert response.status_code == 422
        assert "token=secret" not in response.text


def test_configuration_change_mid_check_invalidates_conclusion(admin, config, monkeypatch):
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"]})
    activate(config)
    def change(*args):
        current = config.data_dir / "current"
        current.unlink()
        directory = config.data_dir / "revisions" / str(uuid4())
        directory.mkdir()
        current.symlink_to(directory)
        return {}
    monkeypatch.setattr(diagnostics, "log_evidence", change)
    result = run(admin, host)
    assert result["configuration_changed"] and result["hosts"][0]["status"] == "unknown"


def test_diagnostic_does_not_hold_a_database_writer_lock(admin, config, monkeypatch):
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"]})
    activate(config)
    def other_writer(*args):
        with Database(config).session() as session:
            obj = session.get(Resource, host)
            obj.version += 1
        return {}
    monkeypatch.setattr(diagnostics, "log_evidence", other_writer)
    assert run(admin, host)["hosts"][0]["status"] == "no_block_found"


@pytest.mark.parametrize("status,changed", [("applying", True), ("rolling_back", True), ("awaiting_confirmation", False)])
def test_reload_or_rollback_needs_a_fresh_check(admin, config, status, changed):
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"]})
    activate(config)
    (config.data_dir / "run/apply-journal.json").write_text(json.dumps({"status": status}))
    result = run(admin, host)
    assert result.get("configuration_changed", False) == changed
    assert result["hosts"][0]["status"] == ("unknown" if changed else "no_block_found")


def test_crowdsec_saved_preview_never_calls_live_api(admin, config, monkeypatch):
    profile = add(config, "crowdsec-profiles", {})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "crowdsec_profile_id": profile})
    monkeypatch.setattr(diagnostics, "fetch_crowdsec", lambda *args: pytest.fail("must use applied settings"))
    assert run(admin, host)["hosts"][0]["status"] == "unknown"


def test_user_agent_and_site_certificate_checks(admin, config):
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "blocked_user_agents": ["Scraper"]})
    add(config, "sites", {"domains": ["site.example.test"], "root_id": "site", "certificate_id": "not-ready"})
    add(config, "streams", {"listen_port": 19090, "host": "127.0.0.1", "port": 9090})
    add(config, "proxy-hosts", {"domains": ["disabled.example.test"]}, enabled=False)
    activate(config)
    assert run(admin, host, user_agent="Example Scraper 1.0")["hosts"][0]["status"] == "blocked"
    assert run(admin, host, user_agent="Browser")["hosts"][0]["status"] == "no_block_found"
    assert run(admin, host)["hosts"][0]["status"] == "conditional"
    results = {obj["kind"]: obj for obj in run(admin)["hosts"] if obj["kind"] != "proxy-hosts"}
    assert results["sites"]["status"] == "blocked"
    assert results["streams"]["status"] == "unknown"


@pytest.mark.parametrize("payload", [None, []])
def test_lapi_clear_requires_a_valid_response(config, payload):
    revision_id = lapi_setup(config)
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=json.dumps(payload)))) as client:
        result = diagnostics.crowdsec_decisions(config, IP, revision_id, client)
    assert result["status"] == "ok" and result["decisions"] == []


def test_manager_agent_and_lapi_use_active_credentials_without_returning_them(admin, config, monkeypatch):
    profile = add(config, "crowdsec-profiles", {"lapi_url": "http://wrong-saved-origin:9999"})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "crowdsec_profile_id": profile})
    directory = activate(config)
    (directory / "crowdsec.conf").write_text("API_URL=http://127.0.0.1:8080\nAPI_KEY=diagnostic-only-fake-key\n")
    queried = []
    def handler(request):
        queried.append(request)
        return httpx.Response(200, json=[{"type": "ban", "scope": "Range", "value": "203.0.113.0/24",
                                         "scenario": "http-probing", "origin": "crowdsec", "duration": "10m"}])
    original = diagnostics.crowdsec_decisions
    def from_agent(config, ip, revision_id):
        with httpx.Client(transport=httpx.MockTransport(handler)) as lapi:
            return original(config, ip, revision_id, lapi)
    monkeypatch.setattr(diagnostics, "crowdsec_decisions", from_agent)
    with TestClient(create_agent(config)) as agent, Database(config).session() as session:
        report = diagnostics.diagnose(session, config, diagnostics.AccessTest(ip=IP, resource_id=host), agent)
    assert queried[0].url.host == "127.0.0.1"
    assert queried[0].headers["x-api-key"] == "diagnostic-only-fake-key"
    assert report["hosts"][0]["status"] == "blocked"
    assert "diagnostic-only-fake-key" not in json.dumps(report)
    assert "http-probing" in json.dumps(report)


@pytest.mark.parametrize("action,users,expected,bypassed", [
    ("allow", [], "no_block_found", True),
    ("deny", ["user"], "conditional", False),
    ("deny", [], "blocked", False),
])
def test_satisfy_any_can_skip_bouncer_but_clear_crowdsec_does_not_override_acl(admin, config, monkeypatch, action, users, expected, bypassed):
    acl = add(config, "access-lists", {"rules": [{"action": action, "address": "all"}], "satisfy": "any", "users": users})
    cs = add(config, "crowdsec-profiles", {"appsec": False})
    host = add(config, "proxy-hosts", {"domains": ["app.example.test"], "access_ids": [acl], "crowdsec_profile_id": cs})
    activate(config)
    monkeypatch.setattr(diagnostics, "fetch_crowdsec", lambda *args: {"status": "ok", "decisions": [
        {"type": "ban", "scope": "Ip", "value": IP},
    ]})
    result = run(admin, host)["hosts"][0]
    assert result["status"] == expected
    assert any(item["code"] == "crowdsec_bypassed" for item in result["checks"]) == bypassed
    monkeypatch.setattr(diagnostics, "fetch_crowdsec", lambda *args: {"status": "ok", "decisions": []})
    if action == "deny" and not users:
        assert run(admin, host)["hosts"][0]["status"] == "blocked"
