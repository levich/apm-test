import io
import tarfile

import httpx
import pytest
from sqlalchemy import select

from apm import geoip
from apm.db import Audit, Database, Job, Resource, Revision, state_get
from apm.schemas import GeoPolicy
from apm.worker import Worker


def mmdb(edition, padding=0):
    """Generate an empty MMDB tree and metadata, without bundling real databases."""
    def encode(value):
        if isinstance(value, str):
            raw = value.encode()
            return bytes([0x40 + len(raw)]) + raw
        if isinstance(value, int):
            raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
            return bytes([0xA0 + len(raw)]) + raw
        if isinstance(value, list):
            return bytes([len(value), 4]) + b"".join(encode(item) for item in value)
        return bytes([0xE0 + len(value)]) + b"".join(encode(k) + encode(v) for k, v in value.items())

    metadata = {
        "binary_format_major_version": 2, "binary_format_minor_version": 0,
        "build_epoch": 1, "database_type": edition, "description": {},
        "ip_version": 4, "languages": [], "node_count": 1, "record_size": 24,
    }
    return b"\x00\x00\x01" * 2 + bytes(16 + padding) + b"\xab\xcd\xefMaxMind.com" + encode(metadata)


def profile(admin, data=None, credentials=None):
    response = admin.post("/api/v1/resources/geo-policies", json={
        "name": "Geo", "data": data or {}, **({"credentials": credentials} if credentials else {}),
    })
    assert response.status_code == 201, response.text
    return response.json()


def upload_files(country=None, asn=None):
    return {
        "country": ("country.mmdb", country if country is not None else mmdb("GeoLite2-Country")),
        "asn": ("asn.mmdb", asn if asn is not None else mmdb("GeoLite2-ASN")),
    }


def test_manual_upload_installs_pair_updates_all_profiles_and_enqueues_apply(admin, config):
    first = profile(admin)
    second = profile(admin, {"database_source": "github"})
    url = f"/api/v1/resources/geo-policies/{first['id']}/upload-database"
    # A legitimate upload larger than the generic 8 MiB request limit must succeed.
    files = upload_files(country=mmdb("GeoLite2-Country", 9 * 1024**2))
    response = admin.post(url, files=files)
    assert response.status_code == 200, response.text
    result = response.json()
    root = config.data_dir / "geoip" / result["version"]
    assert (root / "GeoLite2-Country.mmdb").read_bytes() == files["country"][1]
    assert (root / "GeoLite2-ASN.mmdb").read_bytes() == files["asn"][1]
    db = Database(config)
    with db.session() as session:
        for item in (first, second):
            obj = session.get(Resource, item["id"])
            assert obj.data["database_version"] == result["version"]
            assert obj.version == item["version"] + 1
        assert session.get(Resource, second["id"]).data["database_source"] == "github"
        assert state_get(session, "geoip_database")["source"] == "manual"
        assert session.get(Job, result["operation_id"]).kind == "apply"
        snapshot = session.get(Revision, result["revision_id"]).snapshot
        assert all(obj["data"]["database_version"] == result["version"] for obj in snapshot)
        assert session.scalar(select(Audit).where(Audit.action == "geoip.upload"))
    new_profile = profile(admin)
    assert new_profile["data"]["database_version"] == result["version"]


@pytest.mark.parametrize("invalid", [b"", b"not an MMDB", b"\xab\xcd\xefMaxMind.com", mmdb("GeoLite2-ASN")])
def test_invalid_upload_preserves_previous_version_and_does_not_enqueue(admin, config, invalid):
    obj = profile(admin)
    url = f"/api/v1/resources/geo-policies/{obj['id']}/upload-database"
    previous = admin.post(url, files=upload_files()).json()
    db = Database(config)
    with db.session() as session:
        jobs = list(session.scalars(select(Job.id)))
    assert admin.post(url, files=upload_files(country=invalid)).status_code == 422
    assert admin.post(url, files=upload_files(asn=mmdb("GeoLite2-Country") if invalid == mmdb("GeoLite2-ASN") else invalid)).status_code == 422
    assert admin.get("/api/v1/resources/geo-policies").json()[0]["data"]["database_version"] == previous["version"]
    with db.session() as session:
        assert list(session.scalars(select(Job.id))) == jobs
    assert len(list((config.data_dir / "geoip").iterdir())) == 1


def test_upload_requires_pair_limits_authentication_admin_and_csrf(admin, config, monkeypatch):
    obj = profile(admin)
    url = f"/api/v1/resources/geo-policies/{obj['id']}/upload-database"
    assert admin.post(url, files={"country": ("country.mmdb", mmdb("GeoLite2-Country"))}).status_code == 422
    assert admin.post(url, files=upload_files(), headers={"X-CSRF-Token": "bad"}).status_code == 403
    monkeypatch.setattr(geoip, "MAX_MMDB_SIZE", 100)
    assert admin.post(url, files=upload_files()).status_code == 422
    assert admin.post(url, content=b"", headers={"Content-Length": str(geoip.MAX_UPLOAD_SIZE + 1)}).status_code == 413
    assert admin.post("/api/v1/resources/geo-policies", content=b"", headers={"Content-Length": str(9 * 1024**2)}).status_code == 413
    assert admin.post("/api/v1/resources/geo-policies/missing/upload-database", files=upload_files()).status_code == 404
    admin.post("/api/v1/users", json={"email": "reader@example.com", "password": "reader-password-123", "role": "observer"})
    login = admin.post("/api/v1/auth/login", json={"email": "reader@example.com", "password": "reader-password-123"})
    admin.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    assert admin.post(url, files=upload_files()).status_code == 403
    assert admin.post(url.replace("upload-database", "update-database")).status_code == 403
    admin.cookies.clear()
    assert admin.post(url, files=upload_files()).status_code == 401


@pytest.mark.parametrize("source", ["github", "maxmind"])
def test_updates_use_selected_source_and_keep_maxmind_credentials_off_github(admin, config, source):
    obj = profile(admin, {"database_source": source}, {"account_id": "account", "license_key": "license"})
    requests = []

    def handler(request):
        requests.append(request)
        edition = next(edition for edition in geoip.EDITIONS if edition in request.url.path)
        data = mmdb(edition)
        if source == "maxmind":
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                info = tarfile.TarInfo(f"{edition}_20261207/{edition}.mmdb")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            data = buffer.getvalue()
        return httpx.Response(200, content=data)

    # Verify the same function dispatched by the real worker.
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = geoip.update(Database(config), config, obj["id"], client)
        assert not client.is_closed
    assert len(requests) == 2
    for request in requests:
        if source == "github":
            assert str(request.url).startswith("https://raw.githubusercontent.com/P3TERX/GeoLite.mmdb/download/")
            assert "authorization" not in request.headers
        else:
            assert request.url.host == "download.maxmind.com"
            assert request.url.params["suffix"] == "tar.gz"
            assert request.headers["authorization"].startswith("Basic ")
    with Database(config).session() as session:
        assert state_get(session, "geoip_database")["source"] == source
        assert session.get(Resource, obj["id"]).data["database_version"] == result["version"]


def test_github_without_credentials_and_worker_dispatch(admin, config, monkeypatch):
    obj = profile(admin, {"database_source": "github", "github_repository": "https://github.com/example/mmdb.git/", "github_ref": "main"})
    def handler(request):
        assert request.url.path.startswith("/example/mmdb/main/")
        return httpx.Response(200, content=mmdb(request.url.path.split("/")[-1].removesuffix(".mmdb")))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(geoip.httpx, "Client", lambda **kwargs: client)
    queued = admin.post(f"/api/v1/resources/geo-policies/{obj['id']}/update-database").json()
    with Database(config).session() as session:
        job = session.get(Job, queued["operation_id"])
        worker = object.__new__(Worker)
        worker.db, worker.config = Database(config), config
        kind, payload = job.kind, job.payload
    result = worker.execute(kind, payload)
    assert len(result["version"]) == 64
    assert client.is_closed


@pytest.mark.parametrize("failure", ["404", "html", "oversized", "invalid-archive"])
def test_failed_download_keeps_installed_pair(admin, config, monkeypatch, failure):
    source = "maxmind" if failure == "invalid-archive" else "github"
    obj = profile(admin, {"database_source": source}, {"account_id": "account", "license_key": "license"})
    previous = admin.post(f"/api/v1/resources/geo-policies/{obj['id']}/upload-database", files=upload_files()).json()
    if failure == "oversized":
        monkeypatch.setattr(geoip, "MAX_MMDB_SIZE", 1024)
    def handler(request):
        if "Country" in request.url.path and failure != "invalid-archive":
            return httpx.Response(200, content=mmdb("GeoLite2-Country"))
        return httpx.Response(404 if failure == "404" else 200,
                              content=b"x" * (1025 if failure == "oversized" else 50))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError):
            geoip.update(Database(config), config, obj["id"], client)
    with Database(config).session() as session:
        assert state_get(session, "geoip_database")["version"] == previous["version"]
    assert len(list((config.data_dir / "geoip").iterdir())) == 1


def test_maxmind_requires_credentials_and_no_client_is_created(admin, config, monkeypatch):
    obj = profile(admin)
    monkeypatch.setattr(geoip.httpx, "Client", lambda **kwargs: pytest.fail("must validate credentials first"))
    with pytest.raises(ValueError, match="account_id and license_key"):
        geoip.update(Database(config), config, obj["id"])


@pytest.mark.parametrize("repository", ["https://evil.example/a/b", "https://github.com/a/b?token=secret", "a/../b", "a/..", "a/b/c", "https://user:pass@github.com/a/b"])
def test_repository_validation(repository):
    with pytest.raises(ValueError):
        GeoPolicy(github_repository=repository)


@pytest.mark.parametrize("ref", ["../main", "main/../../x", "main?token=secret", "main#tag", "/main", "main.lock", "main//x"])
def test_ref_validation(ref):
    with pytest.raises(ValueError):
        GeoPolicy(github_ref=ref)
