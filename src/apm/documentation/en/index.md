# Angie Proxy Manager guide

Start with installation and system settings, then create routes and check Operations. Each article covers purpose, permissions, settings and current implementation limits.

UI screenshots: [dashboard and mobile theme](dashboard.md), [host creation, SSL and field help](proxy-hosts.md), [static sites / PHP](sites.md), [certificates](certificates.md), [packaged guide](documentation.md). Screenshots show an example instance without Angie or a worker.

## Sections

- [Request check order and certificate sign-in](request-checks.md)
- [IP access diagnostics](diagnostics.md)

- [Access lists](access-lists.md)
- [API and computed status](api.md)
- [Audit](audit.md)
- [External authentication](auth-providers.md)
- [Certificates](certificates.md)
- [Local CLI](cli.md)
- [Client certificates](client-cas.md)
- [Configuration files](configuration-files.md)
- [CrowdSec / AppSec](crowdsec-profiles.md)
- [Dashboard](dashboard.md)
- [Installation and Compose](deployment.md)
- [Docker discovery](discovery.md)
- [DNS providers](dns-profiles.md)
- [Documentation](documentation.md)
- [ECH keys](ech.md)
- [System settings](environment.md)
- [GeoIP rules](geo-policies.md)
- [Response headers](header-policies.md)
- [Imports and backups](imports.md)
- [Logs](logs.md)
- [Metrics](metrics.md)
- [Operations](operations.md)
- [Proxy hosts](proxy-hosts.md)
- [Redirects](redirect-hosts.md)
- [Server settings](runtime.md)
- [Account security](security.md)
- [Static sites / PHP](sites.md)
- [TCP / UDP](streams.md)
- [TLS policies](tls-policies.md)
- [Upstream groups](upstreams.md)
- [Users](users.md)

Saving and applying are separate stages. Do not assume a resource is active before successful completion. Observers read; operators manage routes/ACLs/upstreams; administrators also manage policies, certificates, users, imports and system actions.
