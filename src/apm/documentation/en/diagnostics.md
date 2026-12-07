# IP access diagnostics

[Request check order and sign-in diagram](request-checks.md) describe actual Angie phases. IP diagnostics does not receive the client's TLS certificate: client_certificate_bypass is reported as conditional “certificate or external authentication”, with the client CA verify mode shown separately. Forwarding a certificate to the service does not itself grant access.

Administrators can open Diagnostics and click “Test IP access”. Enter the client's IPv4/IPv6 address, a host or service, and the request path. Select all hosts for an overview. An optional User-Agent lets the report evaluate that filter. Proxy, redirect, site and TCP/UDP rows include a shortcut to diagnostics for that resource.

## Checks

- The applied APM snapshot: ordered access lists, the first matching rule, implicit `deny all`, `satisfy any/all`, Basic Auth and path-level ACL inheritance/replacement/public mode. The longest matching location prefix is selected. ACME and Authentik service paths are handled separately.
- GeoIP Country/ASN lookups using the MMDB version referenced by the applied policy: allow/deny, private/unknown exceptions and country/ASN combinations. An unreadable database produces an unknown result.
- Current CrowdSec IP/range decisions, including type, scenario, origin and duration. The Unix agent queries LAPI from Angie's environment, using the active `crowdsec.conf` key. Observe mode shows decisions without claiming an enforced block. CAPTCHA and challenges require client interaction. LAPI errors are shown with the configured failure action.
- Other possible restrictions: external authentication, client certificates, a host certificate that is not ready, User-Agent filters, request/connection limits and custom configuration snippets.
- Recent access/error log entries for the exact IP, including equivalent IPv6 spellings. Selecting a host limits records to its domains. Recognized messages identify ACL, CrowdSec/AppSec, limits and backend errors. HTTP 403 alone is not attributed to GeoIP or CrowdSec.

The check is read-only and sends no HTTP request with a spoofed client address. CrowdSec decisions are read using authenticated LAPI query mode, like the configured bouncer; see the [CrowdSec documentation](https://docs.crowdsec.net/docs/local_api/bouncers/).


With `satisfy any`, an IP allow can skip the CrowdSec/AppSec access handler; the report identifies this bypass even when LAPI contains a ban. Basic Auth or external auth_request with `satisfy any` can make the outcome depend on credentials. A clear CrowdSec decision does not itself override an ACL deny.

## Results

“Blocking rule found” means a deny was found in the checked active settings. “Depends on the request” requires client or request data. “Could not fully determine” means data is unavailable or custom configuration requires review. “No IP block found” means the checked rules have no matching deny; it does not guarantee HTTP 200.

Before the first apply, or if the active snapshot is unavailable, the report previews saved settings. Pending changes do not replace applied rules in the report. A configuration change or reload/rollback during the check requires a fresh test. Diagnostics do not enqueue apply, remove bans or change policies.

AppSec depends on the real method, URI, headers and body. External firewalls, CDNs, application rules and system Angie configuration outside APM are not automatically evaluated. TCP/UDP services do not use the HTTP GeoIP/ACL policies; their report states this limit.

## Logs and the real client IP

Historical evidence is separate from current policies: a past denial does not prove a current block. Searches cover at most the last 4 MiB and 10,000 lines of each current log, returning up to 50 matches per log. Rotated logs, the system Angie's separate global log and CrowdSec's own log files are not read. IP masking can remove full addresses from access logs; no matches does not prove access is allowed. The path selects the evaluated rules; log evidence covers all requests from the IP to the selected host.

Enter the address Angie uses after real-IP/PROXY protocol processing. Behind a CDN or reverse proxy, review trusted networks in [Server settings](runtime.md). Incorrect real-IP forwarding can cause the intermediate proxy address to be checked or blocked.

## API

`GET /api/v1/diagnostics/targets` returns available targets and the configuration basis. `POST /api/v1/diagnostics/ip-access` accepts `ip`, optional `resource_id`, `path` (default `/`) and optional `user_agent`. Administrator authentication and `X-CSRF-Token` are required. The response includes `configuration`, `hosts`, `logs` and a timestamp, without secrets. Reports include up to 200 targets; select a specific resource to inspect others.

[Logs](logs.md) · [GeoIP rules](geo-policies.md) · [CrowdSec / AppSec](crowdsec-profiles.md) · [Index](index.md)
