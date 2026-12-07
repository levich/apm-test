# Request check order

Angie phases determine execution order, rather than form fields or directive placement. This describes ordinary APM proxy-host requests with the default `satisfy all` and the pinned Angie 1.12.4 build. Disabled checks are skipped. Administrator snippets and existing-Angie global settings can change processing.

| Stage | Checks and result |
| --- | --- |
| 1. TLS / mTLS | On HTTPS, Angie requests a client certificate according to the client CA profile. It checks trust, validity, chain depth and an uploaded CRL. An invalid or missing required certificate stops the request before external authentication. Plain HTTP has no TLS client certificate. |
| 2. Early HTTP checks | Server-level User-Agent filtering, longest matching location prefix and request body size. In an ordinary location, geography denial returns 403, followed by an HTTP → HTTPS 308 redirect when configured. |
| 3. Limits | Configured request-rate and concurrent-connection limits run before the access phase. |
| 4. IP ACL | Lists are combined in selection order; the first matching rule decides the IP result. APM appends deny all when rules exist without an all entry. Empty IP rules impose no IP restriction. |
| 5. Basic Auth | Checks configured users and passwords from the effective access lists. |
| 6. External authentication | An internal auth_request asks the provider to check the session. 2xx continues, 401 becomes a 302 sign-in redirect when redirect_login is enabled, and 403 denies access. Other statuses or an unavailable service cause an error rather than granting access. Certificate sign-in can return a local 204 at this stage without contacting the service. |
| 7. CrowdSec / AppSec | The Lua handler at the end of the access phase checks IP decisions and, when enabled, the actual request. Observe mode, CAPTCHA and the configured integration failure action apply. |
| 8. Backend | The request reaches the application after the checks pass. Known identity headers come from allowed authentication response headers; X-SSL-Client-* headers are not sent to the application. |

## Certificate or external sign-in flow

This diagram works in the offline guide without JavaScript. Enable `client_certificate_bypass` in the [authentication profile](auth-providers.md), set the client CA to `verify=optional`, and enable HTTPS plus HTTP → HTTPS on the host. Effective `satisfy`, taken from the first ACL, must be `all`. Without an ACL, APM explicitly sets `satisfy all`, including in existing-Angie mode.

```text
HTTPS → verify client certificate
  ├─ invalid → reject
  └─ valid or absent
       ↓ User-Agent → location → GeoIP → limits → IP ACL → Basic Auth
       ↓ auth_request
       ├─ verified certificate (SUCCESS) → local 204
       └─ no certificate → external service
                            ├─ 2xx → continue
                            ├─ 401 → sign-in (302) or 401
                            └─ 403 / error → deny / error
       ↓ CrowdSec / AppSec
       ↓ application
```

A certificate replaces only external sign-in. IP, Basic Auth, geography, limits and CrowdSec/AppSec still apply. Merely providing PEM data or an HTTP header is insufficient: the selected CA verification must return `SUCCESS`. Local authorization does not create user identity headers or an external session cookie. If the application requires provider identity, leave bypass disabled and forward the certificate to the authentication service instead.

## Combining and inheriting policies

- `satisfy all` requires all configured access handlers to pass. With `satisfy any`, an IP, Basic Auth or auth_request allow can skip later access handlers, including CrowdSec. Required mTLS, early denials and limits are outside this alternative. APM rejects certificate sign-in combined with an effective `satisfy any`.
- The first ACL supplies `satisfy` and `pass_auth`. A location in `inherit` mode uses its selected lists or inherits the host lists; `replace` requires its own lists; `public` removes only IP ACL and Basic Auth.
- Locations without their own external authentication profile inherit the host profile. Both new options belong to the profile and affect every host and path using it. mTLS applies to the whole HTTPS host, including service paths.
- ACME `/.well-known/acme-challenge/` and Authentik `/outpost.goauthentik.io/` use separate locations without the ordinary IP ACL, Basic Auth, auth_request, geography denial or CrowdSec checks. Server-level User-Agent filtering and HTTPS mTLS still apply. HTTP ACME remains available without mTLS. Authentik start/callback routes must not require their own external authentication.
- An ordinary path returns 503 while the host's server certificate is not ready; the backend remains inaccessible.

## Angie documentation

- [SSL: ssl_verify_client, CRL, errors and certificate variables](https://en.angie.software/angie/docs/configuration/modules/http/http_ssl/).
- [HTTP: satisfy and location selection](https://en.angie.software/angie/docs/configuration/modules/http/).
- [Access: allow/deny order](https://en.angie.software/angie/docs/configuration/modules/http/http_access/), [Basic Auth](https://en.angie.software/angie/docs/configuration/modules/http/http_auth_basic/), [Auth Request: subrequest statuses](https://en.angie.software/angie/docs/configuration/modules/http/http_auth_request/).
- [Rewrite: if and return before access checks](https://en.angie.software/angie/docs/configuration/modules/http/http_rewrite/).
- [Limit Req](https://en.angie.software/angie/docs/configuration/modules/http/http_limit_req/), [Limit Conn](https://en.angie.software/angie/docs/configuration/modules/http/http_limit_conn/), [Proxy: proxy_set_header](https://en.angie.software/angie/docs/configuration/modules/http/http_proxy/).
- [Lua in Angie](https://en.angie.software/angie/docs/configuration/modules/external-modules/lua/) and [access_by_lua_file: end of the access phase](https://github.com/openresty/lua-nginx-module/tree/v0.10.29#access_by_lua_file).

[External authentication](auth-providers.md) · [Client CAs](client-cas.md) · [IP diagnostics](diagnostics.md) · [Contents](index.md)
