# GeoIP rules

Country/ASN restrictions. Upload MMDB files or download them from MaxMind or a public GitHub repository, then attach the policy to a host. Requires GeoIP2. Set private/unknown behavior explicitly. Administrator-only.

## Uploading and updating MMDB

Create and save a profile before attaching it to a host. Choose one of three methods:

- **Files:** click “Upload MMDB files” in the profile row and select both Country and ASN databases. Upload two unpacked `.mmdb` files, up to 256 MiB each. APM validates the format and database type; a City database cannot replace Country. No credentials are needed.
- **GitHub:** select `database_source=github`, enter a public repository and a branch, tag or commit. For example, `https://github.com/P3TERX/GeoLite.mmdb` with `download`. Save and click “Update MMDB”. The selected revision must contain `GeoLite2-Country.mmdb` and `GeoLite2-ASN.mmdb` at its root; release assets and archives are not supported. No MaxMind credentials are needed. The worker connects to `raw.githubusercontent.com`.
- **MaxMind:** keep `database_source=maxmind`, save `account_id` and `license_key` in credentials, then click “Update MMDB”.

Wait for a successful apply in Operations; downloads run `geoip.update` first. The installed version is shared by **all GeoIP profiles**. If either file fails validation or download, the version stays unchanged. Manual uploads preserve the configured source for subsequent updates. There is no built-in update schedule.

Administrator authentication and CSRF are required for the API: `POST /api/v1/resources/geo-policies/{id}/upload-database` accepts multipart fields `country` and `asn`; `POST /api/v1/resources/geo-policies/{id}/update-database` downloads from the saved source. For a panel behind your own reverse proxy, set `client_max_body_size 513m` in its server block; APM-managed Angie already includes this limit.

## Settings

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

### `countries`

<!-- setting:countries -->
Uppercase ISO 3166-1 alpha-2 country codes, one per line, such as RU or DE. Requires a loaded GeoIP database.

Format: `array`. Default: `[]`.

Example: `["DE"]`.

### `asns`

<!-- setting:asns -->
Autonomous system numbers without the AS prefix, one per line, in the range 1–4294967295. Requires the ASN database.

Format: `array`. Default: `[]`.

Example: `[64512]`.

### `database_source`

<!-- setting:database_source -->
Source for “Update MMDB”: `maxmind` or `github`. Default: `"maxmind"`. Manual file upload is available with either source.

### `github_repository`

<!-- setting:github_repository -->
Public GitHub repository as `owner/repo` or `https://github.com/owner/repo`. Default: `"P3TERX/GeoLite.mmdb"`. Both MMDB files must be at the root of the selected revision.

### `github_ref`

<!-- setting:github_ref -->
Branch, tag or commit containing the MMDB files. Default: `"download"`, suitable for P3TERX/GeoLite.mmdb. Use a commit to pin a version. For another repository, select its branch containing the databases.

### `database_version`

<!-- setting:database_version -->
Read-only version of installed GeoIP databases. Updated by a file upload or Update MMDB; not entered manually.

Format: `string`. Default: `""`.

Example: `"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"`.

### `mode`

<!-- setting:mode -->
allow permits listed countries/ASNs and denies others; deny blocks listed entries. Configure private and unknown address behavior separately.

Format: `string`. Default: `"deny"`. Constraints: allow / deny.

Example: `"deny"`.

### `allow_private`

<!-- setting:allow_private -->
Allow private and local IPs independently of geography rules. Useful for internal services and checks.

Format: `boolean`. Default: `true`.

Example: `true`.

### `allow_unknown`

<!-- setting:allow_unknown -->
Allow addresses whose country/ASN is unknown to the database. Disabling may block new or unmapped networks.

Format: `boolean`. Default: `true`.

Example: `true`.

## Workflow example

Create a clearly named resource, complete required settings and save. Confirm apply completion in Operations. If angie -t fails, fix settings or dependencies; the previous working configuration remains. Observers read data; administrators delete resources no longer referenced.

[Operations](operations.md) · [System settings](environment.md) · [Contents](index.md)

## Credentials

### `account_id`

<!-- credential:account_id -->
MaxMind account ID for downloading GeoLite2 Country and ASN databases with database_source=maxmind. Not required for GitHub or file uploads.

Format: string. Default: unset; the secret is not displayed after saving.

### `license_key`

<!-- credential:license_key -->
MaxMind license key permitted to download databases, used with database_source=maxmind. Not required for GitHub or file uploads.

Format: string. Default: unset; the secret is not displayed after saving.

