import time

import pytest

from apm.compiler import CLIENT_CERTIFICATE_HEADERS, CompileError, Compiler
from apm.schemas import Access, AuthProvider, ClientCA, Route


def resources(*, bypass=False, forward=False, route=None, verify="optional", satisfy="all"):
    values = [
        ("auth-providers", "auth", AuthProvider(provider="authentik", url="https://auth.example.test",
         client_certificate_bypass=bypass, pass_client_certificate=forward).model_dump()),
        ("client-cas", "ca", ClientCA(verify=verify, fingerprint="b" * 64).model_dump()),
        ("certificates", "cert", {"fingerprint": "a" * 64, "status": "ready", "expires_at": time.time() + 86400}),
        ("access-lists", "acl", Access(satisfy=satisfy, rules=[{"action": "allow", "address": "all"}]).model_dump()),
        ("proxy-hosts", "app", Route.model_validate({
            "domains": ["app.example.test"], "tls": "certificate", "certificate_id": "cert",
            "client_ca_id": "ca", "auth_provider_id": "auth", "access_ids": ["acl"], **(route or {}),
        }).model_dump()),
    ]
    return [{"kind": kind, "id": key, "name": key, "data": data} for kind, key, data in values]


def host_config(config, objects):
    bundle = Compiler(config, {"grpc": True}, config.data_dir / "revisions/test").compile(objects)
    return next(value for name, value in bundle.files.items() if name.endswith(".proxy.conf"))


@pytest.mark.parametrize("forward", [False, True])
@pytest.mark.parametrize("scheme", ["http", "grpc"])
def test_certificate_headers_have_a_single_trusted_source_and_do_not_reach_application(config, forward, scheme):
    text = host_config(config, resources(forward=forward, route={"scheme": scheme}))
    app, auth = text.split("location = /_apm_auth_", 1)
    auth, callback = auth.split("location ^~ /outpost.goauthentik.io/", 1)
    for header, variable in CLIENT_CERTIFICATE_HEADERS.items():
        assert f'{"grpc" if scheme == "grpc" else "proxy"}_set_header {header} "";' in app
        for service_location in (auth, callback):
            value = variable if forward else '""'
            assert f"proxy_set_header {header} {value};" in service_location
    assert "$http_x_ssl_client" not in text


def test_legacy_profiles_keep_external_auth_and_disable_certificate_forwarding(config):
    objects = resources()
    for option in ("pass_client_certificate", "client_certificate_bypass"):
        objects[0]["data"].pop(option)
    text = host_config(config, objects)
    assert "auth_request /_apm_auth_" in text
    assert "$ssl_client_verify = SUCCESS" not in text
    assert "$ssl_client_escaped_cert" not in text


def test_certificate_bypass_is_inside_auth_subrequest_and_inherited_by_locations(config):
    text = host_config(config, resources(bypass=True, route={"locations": [{"path": "/api"}]}))
    assert text.count('if ($ssl_client_verify = SUCCESS) {') == 2
    for part in text.split("location = /_apm_auth_")[1:]:
        assert part.index("internal;") < part.index("$ssl_client_verify = SUCCESS") < part.index("proxy_pass")
        assert "return 204;" in part
    assert "satisfy any" not in text
    assert text.count("satisfy all;") == 2


@pytest.mark.parametrize("route,verify,satisfy,reason", [
    ({"tls": "off"}, "optional", "all", "requires HTTPS"),
    ({"force_ssl": False}, "optional", "all", "force_ssl"),
    ({"client_ca_id": None}, "optional", "all", "client CA"),
    ({}, "on", "all", "verify=optional"),
    ({}, "optional", "any", "satisfy=all"),
    ({"locations": [{"path": "/api", "access_ids": ["any-acl"]}]}, "optional", "all", "satisfy=all"),
])
def test_incompatible_certificate_bypass_configuration_is_rejected(config, route, verify, satisfy, reason):
    objects = resources(bypass=True, route=route, verify=verify, satisfy=satisfy)
    objects.append({"id": "any-acl", "kind": "access-lists", "data": Access(satisfy="any").model_dump()})
    with pytest.raises(CompileError, match=reason):
        host_config(config, objects)


def test_path_provider_override_can_require_external_auth_even_with_certificate(config):
    objects = resources(bypass=True, route={"locations": [{"path": "/identity", "auth_provider_id": "other"}]})
    objects.append({"id": "other", "kind": "auth-providers", "data": AuthProvider(
        provider="authelia", url="https://other.example.test", signin_url="https://other.example.test/login",
    ).model_dump()})
    text = host_config(config, objects)
    assert text.count("$ssl_client_verify = SUCCESS") == 1
    assert text.count("auth_request /_apm_auth_") == 2


def test_public_path_keeps_certificate_auth_and_other_guards(config):
    text = host_config(config, resources(bypass=True, satisfy="any", route={"access_mode": "public"}))
    assert "satisfy any" not in text
    assert "satisfy all;" in text
    assert "ssl_verify_client optional;" in text
    assert "auth_request /_apm_auth_" in text


def test_certificate_bypass_without_acl_sets_satisfy_all_explicitly_in_existing_mode(config):
    settings = config.model_copy(update={"angie_mode": "existing"})
    text = host_config(settings, resources(bypass=True, route={"access_ids": []}))
    assert "satisfy all;" in text
