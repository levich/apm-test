"""Isolated real-Angie checks for mTLS forwarding and certificate/external sign-in."""

import argparse
import json
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from passlib.hash import apr_md5_crypt

from apm.certificates import install_ca, install_certificate
from apm.compiler import CLIENT_CERTIFICATE_HEADERS, Compiler
from apm.config import Settings
from apm.schemas import Access, AuthProvider, ClientCA, Route


class Authorization(BaseHTTPRequestHandler):
    requests = []

    def do_GET(self):
        self.requests.append(dict(self.headers))
        status = int(self.headers.get("X-Test-Auth-Status", "204" if "session=valid" in
                                          self.headers.get("Cookie", "") else "401"))
        self.send_response(status)
        if status == 204:
            self.send_header("Remote-User", "external-user")
        self.end_headers()

    def log_message(self, *args):
        pass


class Application(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(dict(self.headers)).encode())

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def certificate(name, issuer=None, *, expired=False, server=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    builder = (x509.CertificateBuilder().subject_name(subject)
               .issuer_name(issuer[1].subject if issuer else subject).public_key(key.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=2))
               .not_valid_after(now + timedelta(days=-1 if expired else 2))
               .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                   (issuer[0] if issuer else key).public_key()), critical=False)
               .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                   key_encipherment=server, data_encipherment=False, key_agreement=False,
                   key_cert_sign=issuer is None, crl_sign=issuer is None,
                   encipher_only=False, decipher_only=False), critical=True))
    if issuer:
        builder = builder.add_extension(x509.ExtendedKeyUsage([
            ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    if server:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
    cert = builder.sign(issuer[0] if issuer else key, hashes.SHA256())
    return key, cert


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def item(kind, key, data):
    return {"id": key, "name": key, "kind": kind, "data": data}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), handler) for handler in (Authorization, Application)]
    for service in servers:
        threading.Thread(target=service.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="client-auth-", dir=args.work.resolve()) as temporary:
            root = Path(temporary)
            config = Settings(_env_file=None, data_dir=root)
            ca = certificate("APM test CA")
            valid = certificate("valid-client", ca)
            revoked = certificate("revoked-client", ca)
            clients = {"valid": valid, "expired": certificate("expired-client", ca, expired=True),
                       "revoked": revoked, "untrusted": certificate("untrusted-client", certificate("other CA"))}
            now = datetime.now(UTC)
            crl = (x509.CertificateRevocationListBuilder().issuer_name(ca[1].subject)
                   .last_update(now - timedelta(minutes=1)).next_update(now + timedelta(days=1))
                   .add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(revoked[1].serial_number)
                                            .revocation_date(now - timedelta(minutes=1)).build())
                   .sign(ca[0], hashes.SHA256()))
            installed_ca = install_ca(config, "ca", pem(ca[1]), crl.public_bytes(serialization.Encoding.PEM))
            server_key, server_cert = certificate("localhost", ca, server=True)
            installed = install_certificate(config, "cert", pem(server_cert), key_pem(server_key), ["localhost"])
            trust = root / "trust.pem"
            trust.write_bytes(pem(ca[1]))
            contexts = {None: ssl.create_default_context(cafile=trust)}
            for name, (key, cert) in clients.items():
                cert_path, key_path = root / f"{name}.pem", root / f"{name}.key"
                cert_path.write_bytes(pem(cert))
                key_path.write_bytes(key_pem(key))
                key_path.chmod(0o600)
                contexts[name] = ssl.create_default_context(cafile=trust)
                contexts[name].load_cert_chain(cert_path, key_path)
            profiles = []
            for name, forward, bypass in (("forward", True, False), ("disabled", False, False),
                                          ("bypass", True, True)):
                profiles.append(item("auth-providers", name, AuthProvider(
                    provider="authelia", url=f"http://127.0.0.1:{servers[0].server_port}",
                    signin_url="https://login.example.test/", pass_client_certificate=forward,
                    client_certificate_bypass=bypass).model_dump()))
            backend = {"host": "127.0.0.1", "port": servers[1].server_port}
            common = {"tls": "certificate", "certificate_id": "cert", "client_ca_id": "ca", **backend}
            resources = [*profiles,
                item("client-cas", "ca", ClientCA(**installed_ca, verify="optional").model_dump()),
                item("certificates", "cert", installed),
                item("access-lists", "deny", Access(rules=[{"action": "deny", "address": "all"}]).model_dump()),
                item("access-lists", "basic", Access(users=["test"]).model_dump()),
                item("proxy-hosts", "app", Route(domains=["localhost"], auth_provider_id="bypass", **common,
                    locations=[
                        {"path": "/forward", "auth_provider_id": "forward", **backend},
                        {"path": "/disabled", "auth_provider_id": "disabled", **backend},
                        {"path": "/deny", "access_ids": ["deny"], **backend},
                        {"path": "/basic", "access_ids": ["basic"], **backend},
                        {"path": "/public", "access_mode": "public", **backend},
                    ]).model_dump()),
                item("client-cas", "required-ca", ClientCA(**installed_ca, verify="on").model_dump()),
            ]
            # Reuse the installed CA version under the required profile's immutable path.
            required_ca = install_ca(config, "required-ca", pem(ca[1]))
            resources[-1]["data"].update(required_ca)
            resources.append(item("proxy-hosts", "required", Route(
                domains=["localhost"], auth_provider_id="forward",
                **{**common, "client_ca_id": "required-ca"}).model_dump()))
            password = apr_md5_crypt.hash("test-password")
            revision = root / "revisions/test"
            bundle = Compiler(config, {}, revision, lambda obj: {"test": password}).compile(resources)
            for name, value in bundle.files.items():
                path = revision / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
            http_port, https_port, required_http, required_https = (free_port() for _ in range(4))
            fragments = []
            for name, value in bundle.files.items():
                if not name.endswith(".proxy.conf"):
                    continue
                plain, secure = ((required_http, required_https) if name.endswith("/required.proxy.conf")
                                 else (http_port, https_port))
                fragments.append(value.replace("listen 80;", f"listen 127.0.0.1:{plain};")
                                 .replace("listen [::]:80;", "")
                                 .replace("listen 443 ssl;", f"listen 127.0.0.1:{secure} ssl;")
                                 .replace("listen [::]:443 ssl;", ""))
            path = root / "angie.conf"
            path.write_text(f'pid "{root}/angie.pid"; error_log "{root}/error.log";\nevents {{}}\nhttp {{\n'
                            "access_log off; ssl_session_tickets off; variables_hash_bucket_size 64;\n"
                            "map $http_upgrade $apm_connection { default upgrade; '' close; }\n"
                            "map $http_host $apm_original_host { default $http_host; '' $host; }\n"
                            + "\n".join(fragments) + "\n}\n")
            subprocess.run([str(args.binary), "-t", "-e", "stderr", "-p", str(root), "-c", str(path)],
                           check=True, capture_output=True)
            process = subprocess.Popen([str(args.binary), "-e", "stderr", "-p", str(root), "-c", str(path),
                                        "-g", "daemon off;"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                for _ in range(50):
                    if process.poll() is not None:
                        raise AssertionError(process.stderr.read().decode())
                    try:
                        with socket.create_connection(("127.0.0.1", https_port), timeout=0.1):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise AssertionError("Angie did not start")

                def request(client=None, path="/", *, required=False, **kwargs):
                    with httpx.Client(verify=contexts[client], trust_env=False, timeout=5) as session:
                        port = required_https if required else https_port
                        return session.get(f"https://localhost:{port}" + path, **kwargs)

                forged = {header: "forged" for header in CLIENT_CERTIFICATE_HEADERS}
                forged["Remote-User"] = "forged"
                start = len(Authorization.requests)
                assert request(headers=forged).status_code == 302
                assert Authorization.requests[-1]["X-SSL-Client-Verify"] == "NONE"
                assert "X-SSL-Client-Cert" not in Authorization.requests[-1]
                for path in ("/", "/public"):
                    response = request("valid", path, headers=forged)
                    assert response.status_code == 200, response.text
                    assert "Remote-User" not in response.json()
                    assert not (set(CLIENT_CERTIFICATE_HEADERS) & response.json().keys())
                assert len(Authorization.requests) == start + 1, "certificate sign-in contacted the provider"
                for name in ("expired", "revoked", "untrusted"):
                    try:
                        response = request(name, headers={"Cookie": "session=valid", **forged})
                        assert response.status_code == 400, (name, response.status_code)
                    except httpx.TransportError:
                        pass  # Some TLS builds reject the connection before an HTTP response.
                assert len(Authorization.requests) == start + 1, "invalid certificate reached external auth"
                assert request("valid", "/deny").status_code == 403
                assert request("valid", "/basic").status_code == 302
                assert len(Authorization.requests) == start + 1
                assert request("valid", "/basic", auth=("test", "test-password")).status_code == 200
                response = request(path="/forward", headers={"Cookie": "session=valid", **forged})
                assert response.status_code == 200 and response.json()["Remote-User"] == "external-user"
                assert Authorization.requests[-1]["X-SSL-Client-Verify"] == "NONE"
                response = request("valid", "/forward", headers={"Cookie": "session=valid", **forged})
                assert response.status_code == 200 and response.json()["Remote-User"] == "external-user"
                received = Authorization.requests[-1]
                assert received["X-SSL-Client-Verify"] == "SUCCESS"
                assert unquote(received["X-SSL-Client-Cert"]) == pem(valid[1]).decode()
                assert received["X-SSL-Client-Subject-DN"] == "CN=valid-client"
                assert received["X-SSL-Client-Issuer-DN"] == "CN=APM test CA"
                assert int(received["X-SSL-Client-Serial"], 16) == valid[1].serial_number
                assert received["X-SSL-Client-Fingerprint"].replace(":", "").lower() == valid[1].fingerprint(hashes.SHA1()).hex()
                assert not (set(CLIENT_CERTIFICATE_HEADERS) & response.json().keys())
                assert request("valid", "/disabled", headers={"Cookie": "session=valid", **forged}).status_code == 200
                assert not (set(CLIENT_CERTIFICATE_HEADERS) & Authorization.requests[-1].keys())
                for status in (403, 500):
                    assert request(headers={"X-Test-Auth-Status": str(status)}).status_code == status
                before = len(Authorization.requests)
                assert request(required=True, headers={"Cookie": "session=valid"}).status_code == 400
                assert len(Authorization.requests) == before
                assert request("valid", required=True, headers={"Cookie": "session=valid"}).status_code == 200
                with httpx.Client(trust_env=False) as session:
                    assert session.get(f"http://localhost:{http_port}/").status_code == 308
                print(json.dumps({"checks": ["angie -t", "certificate sign-in skips external call",
                    "no certificate redirects to sign-in", "expired/revoked/untrusted rejected before auth",
                    "IP deny and Basic Auth preserved", "public location retains certificate authentication",
                    "verified URL-encoded PEM and all metadata forwarded", "forged headers replaced/removed",
                    "certificate data never forwarded to application", "path provider override honored",
                    "external identity preserved", "external 403/500 fail closed", "required mTLS before auth",
                    "HTTP redirects to HTTPS"]}, indent=2))
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
    finally:
        for service in servers:
            service.shutdown()
            service.server_close()


if __name__ == "__main__":
    main()
