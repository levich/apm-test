import hashlib
import io
import struct
import tarfile
from contextlib import nullcontext
from urllib.parse import quote

import httpx
import maxminddb
from sqlalchemy import select, text

from apm.db import Resource, now, state_set
from apm.schemas import GeoPolicy
from apm.security import Vault, atomic_write
from apm.services import enqueue_apply

EDITIONS = ("GeoLite2-Country", "GeoLite2-ASN")
MAX_MMDB_SIZE = 256 * 1024**2
MAX_ARCHIVE_SIZE = 128 * 1024**2
MAX_UPLOAD_SIZE = 2 * MAX_MMDB_SIZE + 1024**2


def validate_mmdb(data, edition):
    if not data or len(data) > MAX_MMDB_SIZE:
        raise ValueError(f"{edition}.mmdb must be nonempty and no larger than 256 MiB")
    try:
        with maxminddb.open_database(io.BytesIO(data), mode=maxminddb.MODE_FD) as reader:
            metadata = reader.metadata()
            if metadata.database_type not in (edition, edition.replace("GeoLite2-", "GeoIP2-")):
                raise ValueError(f"Expected a {edition} database")
            tree_size = metadata.node_count * metadata.record_size // 4
            if (metadata.binary_format_major_version != 2 or metadata.ip_version not in (4, 6)
                    or metadata.record_size not in (24, 28, 32) or metadata.node_count < 1
                    or tree_size + 16 > len(data)):
                raise ValueError("Invalid MMDB search tree or metadata")
            for address in ("1.1.1.1", "8.8.8.8"):
                reader.get(address)
            if metadata.ip_version == 6:
                reader.get("2001:4860:4860::8888")
    except (maxminddb.InvalidDatabaseError, ValueError, TypeError, KeyError, IndexError, struct.error) as error:
        raise ValueError(f"Invalid {edition}.mmdb: {error}") from None


def install(session, config, files, source):
    """Publish a complete validated pair, then switch every policy in one transaction."""
    if set(files) != {edition + ".mmdb" for edition in EDITIONS}:
        raise ValueError("Both GeoLite2-Country.mmdb and GeoLite2-ASN.mmdb are required")
    for edition in EDITIONS:
        validate_mmdb(files[edition + ".mmdb"], edition)
    checksum = hashlib.sha256()
    for edition in EDITIONS:
        checksum.update(files[edition + ".mmdb"])
    version = checksum.hexdigest()
    for name, data in files.items():
        atomic_write(config.data_dir / "geoip" / version / name, data, 0o640)
    for profile in session.scalars(select(Resource).where(Resource.kind == "geo-policies")):
        profile.data = {**profile.data, "database_version": version}
        profile.version += 1
        profile.updated_at = now()
    state_set(session, "geoip_database", {"version": version, "updated_at": now(), **source})
    return {"version": version, **enqueue_apply(session)}


def download(client, url, limit, **kwargs):
    # Enforce the limit while receiving, including responses without Content-Length.
    with client.stream("GET", url, **kwargs) as response:
        if response.is_error:
            raise ValueError("GeoIP download failed: HTTP " + str(response.status_code))
        data = bytearray()
        for chunk in response.iter_bytes(64 * 1024):
            if len(data) + len(chunk) > limit:
                raise ValueError("GeoIP download exceeds the size limit")
            data.extend(chunk)
        return bytes(data)


def update(database, config, resource_id, client=None):
    with database.session() as session:
        profile = session.get(Resource, resource_id)
        if not profile or profile.kind != "geo-policies":
            raise ValueError("GeoIP profile not found")
        settings = GeoPolicy.model_validate(profile.data)
        credentials = (
            Vault(config.data_dir).decrypt(profile.secret)
            if settings.database_source == "maxmind" and profile.secret else {}
        )
    if settings.database_source == "maxmind" and (
        not credentials.get("account_id") or not credentials.get("license_key")
    ):
        raise ValueError("MaxMind account_id and license_key are required")
    files = {}
    source = {"source": settings.database_source}
    context = nullcontext(client) if client is not None else httpx.Client(timeout=60, follow_redirects=True)
    with context as http:
        for edition in EDITIONS:
            if settings.database_source == "github":
                repository, ref = settings.github_repository, settings.github_ref
                data = download(
                    http,
                    f"https://raw.githubusercontent.com/{repository}/{quote(ref, safe='')}/{edition}.mmdb",
                    MAX_MMDB_SIZE,
                )
                source.update(repository=repository, ref=ref)
            else:
                archive = download(
                    http,
                    f"https://download.maxmind.com/geoip/databases/{edition}/download",
                    MAX_ARCHIVE_SIZE,
                    params={"suffix": "tar.gz"},
                    auth=(credentials["account_id"], credentials["license_key"]),
                )
                try:
                    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
                        entries = [
                            entry for entry in bundle
                            if entry.isfile() and entry.name.endswith("/" + edition + ".mmdb")
                        ]
                        if len(entries) != 1 or not 0 < entries[0].size <= MAX_MMDB_SIZE:
                            raise ValueError("Unexpected GeoIP archive contents")
                        data = bundle.extractfile(entries[0]).read(MAX_MMDB_SIZE + 1)
                except (tarfile.TarError, OSError, EOFError):
                    raise ValueError("Invalid GeoIP archive") from None
            files[edition + ".mmdb"] = data
    with database.session() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        return install(session, config, files, source)
