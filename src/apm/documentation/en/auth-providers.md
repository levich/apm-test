# External authentication

External auth_request services. Deploy a compatible service, enter its origin and sign-in URL, then attach the profile to a host/location. APM does not install the authentication service. Profiles are administrator-managed.

## Settings

### `pass_client_certificate`

<!-- setting:pass_client_certificate -->
Forward the client certificate and verification result to the authentication service using the headers below. Disabled by default (`false`). Angie derives values from its TLS connection, replacing client-supplied HTTP headers. When disabled, all listed headers are removed. These headers are also cleared when proxying to the application. For Authentik, this option also applies to outpost start/callback requests.

| Header | Angie value |
| --- | --- |
| `X-SSL-Client-Cert` | `$ssl_client_escaped_cert`: URL-encoded PEM; the service must decode it |
| `X-SSL-Client-Verify` | `$ssl_client_verify`: SUCCESS, NONE or a verification error; may be empty on HTTP |
| `X-SSL-Client-Subject-DN` | `$ssl_client_s_dn` |
| `X-SSL-Client-Issuer-DN` | `$ssl_client_i_dn` |
| `X-SSL-Client-Serial` | `$ssl_client_serial` |
| `X-SSL-Client-Fingerprint` | `$ssl_client_fingerprint`: SHA-1 fingerprint for matching and diagnostics |

Select a client CA on the HTTPS host so Angie requests certificates. No client private key is forwarded. This forwards data; it neither authenticates Angie to the provider with mTLS nor automatically signs a user in. The service must support these headers and enforce its own authorization policy. With verify=on, a missing certificate is rejected before the service; with optional, no certificate produces NONE and empty certificate data. Legacy profiles default to false.

### `client_certificate_bypass`

<!-- setting:client_certificate_bypass -->
Allow sign-in with a valid client certificate: when `$ssl_client_verify = SUCCESS`, the internal auth_request returns 204 without contacting the provider. Without a certificate, normal external authentication applies; its 401 redirects to external sign-in when redirect_login is enabled. Invalid, expired or certificates revoked by an uploaded CRL are rejected earlier. Disabled by default (`false`), including legacy profiles.

Every host/path using this profile requires HTTPS, HTTP → HTTPS (`force_ssl`), a selected client CA with `verify=optional`, and effective `satisfy=all` (taken from the first ACL). Incompatible combinations are rejected during configuration generation, preserving the previous active version. Saving a profile alone does not establish that it has been applied to a host.

Bypass replaces only the external service call: IP ACL, Basic Auth, geography, limits and CrowdSec/AppSec remain. A local 204 does not create identity headers or an external session cookie. If the application needs provider identity, use pass_client_certificate without bypass. With both options enabled, a valid certificate skips the external call, so the service does not receive it in that auth_request.

Both options apply to the entire profile, including locations inheriting it from the host. Setup and diagram: [Request check order](request-checks.md). See [Angie SSL](https://en.angie.software/angie/docs/configuration/modules/http/http_ssl/) for certificate variables/encoding and [Auth Request](https://en.angie.software/angie/docs/configuration/modules/http/http_auth_request/) for 2xx/401/403 handling.

### `name`

<!-- setting:name -->
A label for finding and selecting this resource, e.g. test. It does not change its ID or linked resources.

Format: `string`. Default: `required`. Constraints: minLength=1; maxLength=128.

Example: `"test"`.

### `enabled`

<!-- setting:enabled -->
Include this resource in the generated configuration. Disabling keeps its settings in the panel. The change takes effect after saving and a successful apply.

Format: `boolean`. Default: `true`.

Example: `true`.

### `provider`

<!-- setting:provider -->
auth_request service type. APM selects endpoints and allowed headers for Authelia, Authentik, OAuth2 Proxy, TinyAuth, VoidAuth or Anubis.

Format: `string`. Default: `required`. Constraints: authelia / authentik / oauth2proxy / tinyauth / voidauth / anubis.

Example: `"authelia"`.

### `url`

<!-- setting:url -->
HTTP(S) origin of the external authentication service without a query or path. APM appends the provider endpoint; Angie must reach it.

Format: `string`. Default: `required`.

Example: `"https://auth.example.com"`.

### `signin_url`

<!-- setting:signin_url -->
Authentik generates its start URL automatically from authentik_mode; a manual /login is not used. Other providers require a full sign-in URL when redirect_login is enabled.

Format: `string`. Default: empty; generated automatically for Authentik.

Example for another provider: `"https://auth.example.com/"`.

### `redirect_login`

<!-- setting:redirect_login -->
Redirect auth_request 401 responses to signin_url. Disable for APIs that should return an authentication status instead of a login page.

Format: `boolean`. Default: `true`.

Example: `true`.

### `identity_headers`

<!-- setting:identity_headers -->
Allowed identity headers from the authentication service response. Other known identity headers are cleared to prevent client impersonation.

Format: `array`. Default: `["Remote-User", "Remote-Email", "Remote-Groups"]`. Constraints: Remote-User / Remote-Email / Remote-Groups / X-Auth-Request-User / X-Auth-Request-Email / X-Authentik-Username / X-Authentik-Email / X-Authentik-Groups.

Example: `["Remote-User", "Remote-Email", "Remote-Groups"]`.

## Workflow example

Create a clearly named resource, complete required settings and save. Confirm apply completion in Operations. If angie -t fails, fix settings or dependencies; the previous working configuration remains. Observers read data; administrators delete resources no longer referenced.

[Operations](operations.md) · [System settings](environment.md) · [Contents](index.md)


Identity variables use short unique names compatible with the default variables_hash_bucket_size=64 on Linux. Enabling external authentication does not require increasing the global hash bucket size. HTTPS auth_request upstreams receive their hostname as SNI.


### `authentik_mode`

<!-- setting:authentik_mode -->
Match the Proxy Provider mode in Authentik: single_application (default) or domain_level. In single_application mode APM generates a start URL on the application domain, a public `/outpost.goauthentik.io/*` start/callback route and outpost cookie forwarding. In domain_level mode sign-in starts at the Authentik origin. The original application URL is passed in rd. Authentik signin_url is automatic and hidden in the editor; a manual `/login` is not used. Other providers still require signin_url when redirect_login is enabled.

Legacy Authentik profiles default to single_application. Do not protect the Authentik portal with its own forward-auth profile; APM rejects that configuration before activation. Each virtual host supports one Authentik origin/mode. `/outpost.goauthentik.io` is reserved for protocol routes and must not be configured as a custom location. Test the complete sign-in and return flow, not just an initial 302.
