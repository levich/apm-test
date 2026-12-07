"""Capture the real RU/EN UI using disposable local data and no Angie worker."""

import argparse
import secrets
import socket
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from playwright.sync_api import expect, sync_playwright

from apm.config import Settings
from apm.main import create_app

ROOT = Path(__file__).resolve().parents[1]


def seed(context, url, data):
    response = context.request.post(
        url + "/api/v1/auth/setup",
        data={
            "email": "demo@example.com",
            "password": secrets.token_urlsafe(24),
            "token": (data / "setup.token").read_text().strip(),
        },
    )
    assert response.ok, response.text()
    context.set_extra_http_headers({"X-CSRF-Token": response.json()["csrf_token"]})

    def resource(kind, name, fields, enabled=True):
        response = context.request.post(
            url + "/api/v1/resources/" + kind,
            data={"name": name, "data": fields, "enabled": enabled},
        )
        assert response.status == 201, response.text()
        return response.json()["id"]

    upstream = resource("upstreams", "Application pool", {
        "strategy": "least_conn",
        "peers": [{"host": "app-01", "port": 8080}, {"host": "app-02", "port": 8080}],
    })
    resource("dns-profiles", "Example DNS", {"provider": "yandex", "zone": "example.com"})
    resource("access-lists", "Private network", {
        "rules": [{"action": "allow", "address": "192.0.2.0/24"}, {"action": "deny", "address": "all"}],
    })
    resource("certificates", "Example certificate", {"mode": "custom", "domains": ["portal.example.com"]})
    resource("proxy-hosts", "Customer portal", {
        "domains": ["portal.example.com"], "host": "portal", "port": 3000,
        "compression": "gzip", "locations": [{"path": "/api/", "host": "api", "port": 8080}],
    })
    resource("proxy-hosts", "Application API", {
        "domains": ["api.example.com"], "upstream_id": upstream, "compression": "gzip",
    })
    resource("proxy-hosts", "Monitoring", {"domains": ["status.example.com"], "host": "grafana", "port": 3000})
    resource("proxy-hosts", "Development", {
        "domains": ["dev.example.com"], "host": "development", "port": 8080,
    }, enabled=False)
    resource("streams", "PostgreSQL", {"listen_port": 15432, "host": "database", "port": 5432})
    resource("sites", "Company website", {"domains": ["www.example.com"], "root_id": "company"})


def capture(context, url, output, language):
    context.add_cookies([{"name": "apm_language", "value": language, "url": url}])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda response: errors.append(f"{response.status}: {response.url}")
            if response.status >= 400 else None)
    directory = output / language
    directory.mkdir(parents=True, exist_ok=True)

    def visit(section, ready):
        page.goto(url + "/ui/" + section)
        expect(page.locator(ready).first).to_be_visible()
        expect(page.locator("html")).to_have_attribute("lang", language)

    def shot(name):
        page.evaluate("document.fonts.ready")
        page.mouse.move(0, 0)
        page.screenshot(path=str(directory / (name + ".png")), animations="disabled")
        print(f"Captured {language}/{name}.png", flush=True)

    visit("dashboard", ".dashboard-grid")
    expect(page.locator('[hx-get="/fragments/operations"] .card')).to_be_visible()
    shot("dashboard")
    visit("proxy-hosts", ".resource-title")
    expect(page.locator(".resource-title")).to_have_count(4)
    shot("proxy-hosts")
    page.locator("#create").click()
    expect(page.locator("#editor[open] [data-field='domains'] textarea")).to_be_visible()
    page.locator("#editor-name").fill("Customer portal")
    page.locator('[data-field="domains"] textarea').fill("portal.example.com")
    page.locator('[data-field="host"] input').first.fill("portal")
    page.locator('[data-field="port"] input').first.fill("3000")
    shot("create-host")
    page.locator('[data-field="host"] > .field-help-button').first.click()
    expect(page.locator('[data-field="host"] > .field-help-popup').first).to_be_visible()
    shot("proxy-help")
    page.keyboard.press("Escape")
    page.locator("#proxy-tab-ssl").click()
    page.locator('[data-field="certificate_id"] select').select_option("new")
    page.locator('[data-field="tls"] select').select_option("dns")
    page.locator('[data-field="dns_profile_id"] select').select_option(label="Example DNS")
    page.locator('[data-field="acme_terms_agreed"] input').check()
    shot("proxy-ssl")
    page.locator("#editor-cancel").click()
    visit("sites", ".resource-title")
    page.locator("#create").click()
    expect(page.locator("#editor[open] #editor-name")).to_be_visible()
    page.locator("#editor-name").fill("Company website")
    page.locator('[data-field="domains"] textarea').fill("www.example.com")
    page.locator('[data-field="root_id"] input').fill("company")
    shot("sites")
    page.locator("#editor-cancel").click()
    visit("certificates", ".resource-title")
    shot("certificates")
    # The contents page has no embedded screenshots, avoiding recursive captures.
    visit("documentation/index", ".guide-article h1")
    shot("documentation")
    visit("dashboard", ".dashboard-grid")
    page.locator("#theme-switch").click()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    shot("mobile-dark")
    page.locator("#theme-switch").click()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 1000})
        for section in ("dashboard", "proxy-hosts", "sites", "certificates", "documentation"):
            visit("documentation/" + section, ".guide-article img")
            page.wait_for_function("""() => [...document.querySelectorAll('.guide-article img')]
                .every(image => image.complete && image.naturalWidth > 0)""")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator(".guide-article img").evaluate_all("""images => images.every(image =>
                image.getBoundingClientRect().width <= image.parentElement.clientWidth)""")
    print(f"Verified {language} guide images at desktop and mobile widths", flush=True)
    assert not errors, errors
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "src/apm/static/screenshots")
    parser.add_argument("--browser-executable", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="apm-screenshots-") as temporary, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        data = Path(temporary)
        config = Settings(
            _env_file=None, data_dir=data, database_url=f"sqlite:///{data / 'apm.sqlite3'}",
            agent_socket=data / "run/agent.sock", angie_mode="managed", cookie_secure=False,
            safe_apply=False, oidc_issuer="", oidc_client_id="", oidc_only=False,
        )
        app = create_app(config)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("The disposable screenshot server did not start")
                time.sleep(0.05)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=str(args.browser_executable) if args.browser_executable else None,
                    args=["--disable-gpu"],
                )
                try:
                    with browser.new_context(
                        viewport={"width": 1440, "height": 1000},
                        device_scale_factor=1, locale="en-GB", timezone_id="UTC", color_scheme="light",
                    ) as context:
                        seed(context, url, data)
                        for language in ("ru", "en"):
                            capture(context, url, args.output, language)
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            app.state.db.engine.dispose()


if __name__ == "__main__":
    main()
