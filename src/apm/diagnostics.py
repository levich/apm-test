"""Read-only IP access explanations from an applied snapshot and bounded evidence."""

import ipaddress
import json
import posixpath
import re
from contextlib import nullcontext
from urllib.parse import unquote

import httpx
import maxminddb
from fastapi import HTTPException
from pydantic import Field, field_validator
from sqlalchemy import select

from apm.configuration import active_directory
from apm.db import Resource, Revision, now
from apm.logs import LogQuery, query_logs
from apm.schemas import CrowdSecProfile, Strict
from apm.services import serialize

TARGET_KINDS = {"proxy-hosts", "redirect-hosts", "sites", "streams"}
# Match the compiler's $apm_private map, including its deliberate exclusions.
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7",
))


class IPInput(Strict):
    ip: str = Field(max_length=45)

    @field_validator("ip")
    @classmethod
    def ip_literal(cls, value):
        if "%" in value:
            raise ValueError("An IPv4 or IPv6 address without a zone is required")
        return str(ipaddress.ip_address(value.strip()))


class AccessTest(IPInput):
    resource_id: str | None = Field(default=None, max_length=36)
    path: str = Field(default="/", max_length=2048, pattern=r"^/[^\r\n\x00 ?#]*$")
    user_agent: str | None = Field(default=None, max_length=500, pattern=r"^[^\r\n\x00]*$")

    @field_validator("path")
    @classmethod
    def normalized_path(cls, value):
        value = unquote(value)
        if any(char in value for char in ("\x00", "\r", "\n")):
            raise ValueError("Invalid request path")
        normalized = posixpath.normpath("/" + value.lstrip("/"))
        return normalized + ("/" if value.endswith("/") and normalized != "/" else "")


def context(session, config):
    try:
        directory = active_directory(config.data_dir)
    except (HTTPException, OSError):
        directory = None
    revision = session.get(Revision, directory.name) if directory else None
    saved = [serialize(obj) for obj in session.scalars(select(Resource))]
    resources = revision.snapshot if revision else saved
    def signature(items):
        return sorted((obj["id"], obj.get("version"), obj.get("enabled", True)) for obj in items)
    return resources, {
        "basis": "active" if revision else "saved",
        "revision_id": directory.name if directory else None,
        "pending_changes": bool(revision and signature(resources) != signature(saved)),
        "mode": config.angie_mode,
    }


def targets(session, config):
    resources, configuration = context(session, config)
    return {"configuration": configuration, "targets": [target_summary(obj) for obj in resources
            if obj["kind"] in TARGET_KINDS]}


def target_summary(obj):
    return {"id": obj["id"], "kind": obj["kind"], "name": obj.get("name", obj["id"]),
            "domains": obj["data"].get("domains", []), "enabled": obj.get("enabled", True)}


def check(code, status, **details):
    return {"code": code, "status": status, "details": details}


def certificate_ready(obj):
    data = obj.get("data", {})
    return (obj.get("enabled", True) and data.get("status") in ("ready", "error")
            and (data.get("expires_at") or 0) > now()
            and bool(re.fullmatch(r"[a-f0-9]{64}", data.get("fingerprint") or "")))


def lookup_geo(config, version, ip):
    if not re.fullmatch(r"[a-f0-9]{64}", version):
        return {"available": False}
    try:
        root = config.data_dir / "geoip" / version
        with maxminddb.open_database(root / "GeoLite2-Country.mmdb") as reader:
            country = (reader.get(str(ip)) or {}).get("country", {}).get("iso_code")
        with maxminddb.open_database(root / "GeoLite2-ASN.mmdb") as reader:
            record = reader.get(str(ip)) or {}
        return {"available": True, "country": country, "asn": record.get("autonomous_system_number"),
                "organization": record.get("autonomous_system_organization")}
    except (OSError, ValueError, maxminddb.InvalidDatabaseError):
        return {"available": False}


def geo_check(policy, ip, geo):
    data = policy["data"]
    details = {"policy": policy.get("name", policy["id"]), "mode": data["mode"],
               "database_version": data.get("database_version", ""),
               "countries": data.get("countries", []), "asns": data.get("asns", [])}
    if data.get("allow_private", True) and any(ip in network for network in PRIVATE_NETWORKS):
        return check("geo_private", "pass", **details)
    if not geo["available"]:
        return check("geo_unavailable", "unknown", **details)
    country, asn = geo.get("country"), geo.get("asn")
    country_allowed = (country not in data["countries"] if data["mode"] == "deny"
                       else country in data["countries"]) if country else data.get("allow_unknown", True)
    allowed = country_allowed
    if data.get("asns"):
        asn_allowed = asn not in data["asns"] if data["mode"] == "deny" else asn in data["asns"]
        allowed = country_allowed and asn_allowed if data["mode"] == "deny" else country_allowed or asn_allowed
    return check("geo_policy", "pass" if allowed else "blocked", **details,
                 country=country, asn=asn, organization=geo.get("organization"))


def acl_checks(ids, objects, ip, other_access=False):
    profiles = [objects.get(key) for key in ids]
    if any(not obj or not obj.get("enabled", True) for obj in profiles):
        return [check("policy_unavailable", "unknown")]
    if not profiles:
        return [check("acl_none", "pass")]
    rules = [(obj, rule) for obj in profiles for rule in obj["data"].get("rules", [])]
    users = any(obj["data"].get("users") for obj in profiles)
    satisfy = profiles[0]["data"].get("satisfy", "all")
    match = next(((obj, rule) for obj, rule in rules
                  if rule["address"] == "all" or ip in ipaddress.ip_network(rule["address"], strict=False)), None)
    denied = bool(rules and (not match or match[1]["action"] == "deny"))
    details = {"policies": [obj.get("name", obj["id"]) for obj in profiles], "satisfy": satisfy}
    if match:
        details.update(policy=match[0].get("name", match[0]["id"]), rule=match[1])
    elif rules:
        details["rule"] = {"action": "deny", "address": "all", "implicit": True}
    checks = [check("acl_rule" if rules else "acl_none",
                    "conditional" if denied and satisfy == "any" and (users or other_access)
                    else "blocked" if denied else "pass", **details)]
    if users and not (satisfy == "any" and rules and not denied):
        checks.append(check("basic_auth", "conditional", **details))
    return checks


def crowdsec_decisions(config, ip, revision_id, client=None):
    """Runs in the Unix agent, using the active sidecar and its network namespace."""
    result = {"status": "unavailable", "decisions": []}
    try:
        directory = active_directory(config.data_dir)
        if not directory or directory.name != revision_id:
            return {**result, "reason": "revision_changed"}
        sidecar = directory / "crowdsec.conf"
        if sidecar.is_symlink():
            return {**result, "reason": "crowdsec_config_unavailable"}
        with sidecar.open("rb") as source:
            raw = source.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            raise ValueError("Invalid bouncer configuration")
        values = dict(line.split("=", 1) for line in raw.decode().splitlines() if "=" in line)
        origin = CrowdSecProfile(lapi_url=values["API_URL"]).lapi_url.rstrip("/")
        key = values["API_KEY"]
        if not key or "\r" in key or "\n" in key:
            raise ValueError("Invalid bouncer configuration")
        connection = nullcontext(client) if client is not None else httpx.Client(
            timeout=3, follow_redirects=False, trust_env=False,
        )
        with connection as http:
            with http.stream("GET", origin + "/v1/decisions", params={"ip": ip}, headers={"X-Api-Key": key}) as response:
                if response.status_code != 200:
                    return {**result, "reason": "crowdsec_http_error", "http_status": response.status_code}
                body = bytearray()
                for chunk in response.iter_bytes(65536):
                    if len(body) + len(chunk) > 1024**2:
                        raise ValueError("Response too large")
                    body.extend(chunk)
        payload = json.loads(body)
        if payload is None:
            payload = []
        if not isinstance(payload, list) or len(payload) > 1000:
            raise ValueError("Invalid decisions")
        decisions = []
        address = ipaddress.ip_address(ip)
        for item in payload:
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                raise ValueError("Invalid decision")
            scope = str(item.get("scope", "")).lower()
            if scope not in ("ip", "range"):
                continue
            if address not in ipaddress.ip_network(item["value"], strict=False):
                continue
            decisions.append({key: str(item[key])[:500] for key in (
                "type", "scope", "value", "scenario", "origin", "duration",
            ) if item.get(key) is not None})
        if active_directory(config.data_dir) != directory:
            return {**result, "reason": "revision_changed"}
        return {"status": "ok", "decisions": decisions[:50], "checked_at": now()}
    except (httpx.HTTPError, httpx.InvalidURL):
        return {**result, "reason": "crowdsec_connection_error"}
    except (OSError, ValueError, KeyError, TypeError, HTTPException):
        return {**result, "reason": "crowdsec_config_or_response_error"}


def fetch_crowdsec(config, ip, revision_id, client=None):
    try:
        connection = nullcontext(client) if client is not None else httpx.Client(
            transport=httpx.HTTPTransport(uds=str(config.socket)), base_url="http://agent", timeout=6,
            trust_env=False,
        )
        with connection as http:
            response = http.post("/diagnostics/crowdsec", json={"ip": ip, "revision_id": revision_id})
            response.raise_for_status()
            result = response.json()
        if result.get("status") not in ("ok", "unavailable") or not isinstance(result.get("decisions"), list):
            raise ValueError("Invalid agent response")
        return result
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {"status": "unavailable", "reason": "agent_unavailable", "decisions": []}


def log_evidence(config, data, selected):
    ip = ipaddress.ip_address(data.ip)
    def matches(entry):
        try:
            same = ipaddress.ip_address(str(entry.get("ip", ""))) == ip
        except ValueError:
            tokens = re.findall(r"[0-9a-fA-F:.]+", str(entry.get("message", "")))
            same = False
            for token in tokens:
                try:
                    same |= ipaddress.ip_address(token) == ip
                except ValueError:
                    pass
        if not same:
            return False
        if selected:
            host = str(entry.get("host", "")).lower().rstrip(".")
            if host.startswith("["):
                host = host[1:].partition("]")[0]
            elif host.count(":") == 1:
                host = host.split(":", 1)[0]
            domains = selected["data"].get("domains", [])
            if not any(host == domain or (domain.startswith("*.") and host.endswith(domain[1:])) for domain in domains):
                return False
        return True
    results = {}
    for kind in ("access", "error"):
        try:
            result = query_logs(config.data_dir / "logs" / (kind + ".log"), kind, LogQuery(limit=50), predicate=matches)
            result["available"] = True
            for entry in result["entries"]:
                if "message" in entry:
                    entry["message"] = str(entry["message"])[:4000]
                message = str(entry.get("message", "")).lower()
                entry["finding"] = next((code for pattern, code in (
                    ("apm observed", "observed"), ("[crowdsec] denied", "crowdsec_denied"),
                    ("forbidden by rule", "acl_denied"), ("limiting requests", "rate_limit"),
                    ("limiting connections", "connection_limit"), ("too large body", "body_limit"),
                    ("auth request unexpected status", "external_auth"),
                    ("connect() failed", "backend_error"), ("upstream timed out", "backend_error"),
                ) if pattern in message), "http_response" if kind == "access" else "error_record")
                if entry["finding"] == "crowdsec_denied" and "appsec" in message:
                    entry["finding"] = "appsec_denied"
            results[kind] = result
        except OSError:
            results[kind] = {"available": False, "exists": False, "entries": [], "matched": 0}
    return results


def diagnose(session, config, data, agent_client=None):
    resources, configuration = context(session, config)
    objects = {obj["id"]: obj for obj in resources}
    selected = objects.get(data.resource_id) if data.resource_id else None
    if data.resource_id and (not selected or selected["kind"] not in TARGET_KINDS):
        raise HTTPException(404, "Diagnostic target not found")
    hosts = [selected] if selected else [obj for obj in resources if obj["kind"] in TARGET_KINDS]
    ip = ipaddress.ip_address(data.ip)
    crowdsec = None
    if configuration["basis"] == "active" and any(obj["data"].get("crowdsec_profile_id") for obj in hosts):
        crowdsec = fetch_crowdsec(config, data.ip, configuration["revision_id"], agent_client)
    runtime = next((obj["data"] for obj in resources if obj["kind"] == "runtime" and obj.get("enabled", True)), {})
    geodata, results = {}, []
    for obj in hosts[:200]:
        body, checks = obj["data"], []
        if not obj.get("enabled", True):
            results.append({**target_summary(obj), "status": "not_active", "checks": [check("host_disabled", "unknown")]})
            continue
        if obj["kind"] == "proxy-hosts":
            candidates = [part for part in [body, *body.get("locations", [])] if data.path.startswith(part["path"])]
            location = max(candidates, key=lambda part: len(part["path"])) if candidates else None
            certificate = objects.get(body.get("certificate_id"), {})
            ready = certificate_ready(certificate)
            special = data.path.startswith("/.well-known/acme-challenge/") or (
                (body.get("tls", "off") == "off" or ready) and
                data.path.startswith("/outpost.goauthentik.io/") and any(
                    objects.get(part.get("auth_provider_id") or body.get("auth_provider_id"), {}).get("data", {}).get("provider") == "authentik"
                    for part in [body, *body.get("locations", [])]
                )
            )
            if special:
                checks.append(check("special_location", "pass"))
            elif body.get("tls", "off") != "off" and not ready:
                checks.append(check("certificate_unavailable", "blocked"))
            elif location is None:
                checks.append(check("location_unmatched", "unknown"))
            else:
                mode = location.get("access_mode", "inherit")
                ids = [] if mode == "public" else location.get("access_ids") or (body.get("access_ids", []) if mode == "inherit" else [])
                auth_id = location.get("auth_provider_id") or body.get("auth_provider_id")
                # The bouncer declines allowed requests; it does not satisfy a denied ACL.
                checks.extend(acl_checks(ids, objects, ip, bool(auth_id)))
                access_profiles = [objects[key]["data"] for key in ids if key in objects]
                any_access = bool(access_profiles and access_profiles[0].get("satisfy") == "any")
                ip_bypasses_access = any_access and any(
                    item["code"] == "acl_rule" and item["status"] == "pass" for item in checks
                )
                auth_may_bypass_access = any_access and (
                    bool(auth_id) or any(profile.get("users") for profile in access_profiles)
                )
                if auth_id:
                    provider = objects.get(auth_id, {})
                    auth_code = ("certificate_or_external_auth"
                                 if provider.get("data", {}).get("client_certificate_bypass") else "external_auth")
                    checks.append(check(auth_code, "conditional", policy=provider.get("name", auth_id)))
                if policy_id := body.get("geo_policy_id"):
                    policy = objects.get(policy_id)
                    if policy:
                        version = policy["data"].get("database_version", "")
                        if version not in geodata:
                            geodata[version] = lookup_geo(config, version, ip)
                        checks.append(geo_check(policy, ip, geodata[version]))
                    else:
                        checks.append(check("policy_unavailable", "unknown"))
                if profile_id := body.get("crowdsec_profile_id"):
                    profile = objects.get(profile_id, {}).get("data", {})
                    details = {"observe": profile.get("observe", False), "failure_action": profile.get("failure_action", "deny")}
                    if ip_bypasses_access:
                        checks.append(check("crowdsec_bypassed", "pass", **details, satisfy="any",
                                            decisions=(crowdsec or {}).get("decisions", [])))
                    elif not crowdsec or crowdsec["status"] != "ok":
                        checks.append(check("crowdsec_unavailable", "unknown", **details,
                                            reason=(crowdsec or {}).get("reason", "active_required"),
                                            http_status=(crowdsec or {}).get("http_status")))
                    elif crowdsec["decisions"]:
                        decision = crowdsec["decisions"][0]
                        checks.append(check("crowdsec_decision", "pass" if profile.get("observe") else
                                            "conditional" if auth_may_bypass_access or decision["type"] in ("captcha", "challenge") else "blocked",
                                            **details, decisions=crowdsec["decisions"]))
                    else:
                        checks.append(check("crowdsec_clear", "pass", **details))
                    if profile.get("appsec") and not ip_bypasses_access:
                        checks.append(check("appsec_request", "pass" if profile.get("observe") else "conditional"))
                if body.get("client_ca_id"):
                    ca = objects.get(body["client_ca_id"], {}).get("data", {})
                    checks.append(check("client_certificate", "conditional", verify=ca.get("verify", "on")))
                if body.get("rate"):
                    checks.append(check("rate_limit", "conditional", rate=body["rate"]))
                if body.get("connection_limit"):
                    checks.append(check("connection_limit", "conditional", limit=body["connection_limit"]))
            if body.get("blocked_user_agents"):
                blocked = data.user_agent is not None and any(value.casefold() in data.user_agent.casefold() for value in body["blocked_user_agents"])
                checks.append(check("user_agent", "blocked" if blocked else "conditional" if data.user_agent is None else "pass"))
        elif obj["kind"] == "streams":
            checks.append(check("stream_scope", "unknown"))
        elif obj["kind"] == "sites" and body.get("certificate_id") and not certificate_ready(objects.get(body["certificate_id"], {})):
            checks.append(check("certificate_unavailable", "blocked"))
        else:
            checks.append(check("no_ip_policy", "pass"))
        if body.get("advanced"):
            checks.append(check("custom_config", "unknown"))
        if runtime.get("stream_snippet" if obj["kind"] == "streams" else "http_snippet"):
            checks.append(check("custom_config", "unknown", scope="runtime"))
        states = {item["status"] for item in checks}
        opaque = body.get("advanced") or runtime.get("stream_snippet" if obj["kind"] == "streams" else "http_snippet")
        status = ("unknown" if configuration["basis"] != "active" or opaque else "blocked" if "blocked" in states
                  else "unknown" if "unknown" in states else "conditional" if "conditional" in states else "no_block_found")
        results.append({**target_summary(obj), "status": status, "checks": checks,
                        "route_path": location["path"] if obj["kind"] == "proxy-hosts" and location else None})
    report = {"ip": data.ip, "path": data.path, "checked_at": now(), "configuration": configuration,
              "hosts": results, "targets_truncated": len(hosts) > 200,
              "logs": log_evidence(config, data, selected),
              "log_ips_masked": runtime.get("mask_log_ips", True), "trusted_proxies": runtime.get("trusted_proxies", [])}
    try:
        current = active_directory(config.data_dir)
        journal = config.data_dir / "run/apply-journal.json"
        transitioning = False
        if journal.exists():
            with journal.open() as source:
                state = json.loads(source.read(1024**2))
            if not isinstance(state, dict):
                raise ValueError("Invalid apply state")
            transitioning = state.get("status") != "awaiting_confirmation"
        if (current.name if current else None) != configuration["revision_id"] or transitioning:
            report["configuration_changed"] = True
            for host in results:
                host["status"] = "unknown"
    except (HTTPException, OSError, ValueError):
        report["configuration_changed"] = True
        for host in results:
            host["status"] = "unknown"
    return report
