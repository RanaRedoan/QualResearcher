"""Update from inside the app: pop-up data, background download with checksum, silent install."""
import hashlib
import io
import json
import time

import pytest
from django.urls import reverse

from desktop import store, updater
from transcription import runner

pytestmark = pytest.mark.django_db

KEY = "AIza" + "x" * 35
INSTALLER = b"MZ fake installer " * 5000
NOTES = """**Download `QualResearcher-Setup-….exe` below** and install it.

### What's new in 1.0.3
- **Parts Gemini refuses** no longer stop the job; see the [guide](https://example.org).
- **Billing** tab with PDF vouchers.

### Earlier
- 1.0.2: Save as Word…
"""


class Resp(io.BytesIO):
    def __init__(self, data, url="https://github.com/x"):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def release(digest=None, url="https://github.com/someone/QualResearcher/releases/download/v1.0.3/QualResearcher-Setup-1.0.3.exe"):
    return {"tag_name": "v1.0.3", "html_url": "https://github.com/someone/QualResearcher/releases/tag/v1.0.3",
            "body": NOTES, "assets": [{"name": "QualResearcher-Setup-1.0.3.exe", "browser_download_url": url,
                                       "size": len(INSTALLER),
                                       "digest": digest or "sha256:" + hashlib.sha256(INSTALLER).hexdigest()}]}


@pytest.fixture
def app(settings, tmp_path, monkeypatch, client):
    settings.DESKTOP, settings.LOCAL_MODE = True, True
    settings.BILLING_ENABLED = settings.REQUIRE_APPROVAL = False
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    settings.GITHUB_REPO, settings.APP_VERSION = "someone/QualResearcher", "1.0.2"
    store.save(name="Rana")
    store.add_key("main", KEY)
    updater._latest.clear()
    updater._snoozed.clear()
    updater._download.clear()
    updater._download["state"] = "idle"
    monkeypatch.setattr(updater, "windows_app", lambda: True)
    started, quits = [], []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kw: started.append(args))
    monkeypatch.setattr(updater, "_quit", lambda: quits.append(1))
    client.get(reverse("dashboard"))
    yield {"started": started, "quits": quits, "monkeypatch": monkeypatch}
    updater._latest.clear()
    updater._download.clear()


def serve(monkeypatch, rel, installer=INSTALLER):
    def urlopen(req, timeout):
        url = req.full_url
        if "api.github.com" in url:
            return Resp(json.dumps(rel).encode())
        return Resp(installer, url="https://release-assets.githubusercontent.com/abc")
    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)


def wait_for(state, timeout=5):
    end = time.time() + timeout
    while time.time() < end and updater._download.get("state") not in (state, "failed"):
        time.sleep(0.02)
    return updater._download.get("state")


def test_whats_new_reads_only_this_version():
    assert updater.whats_new(NOTES, "1.0.3") == ["Parts Gemini refuses no longer stop the job; see the guide.",
                                                 "Billing tab with PDF vouchers."]


def test_popup_data_then_later_hides_it_until_next_start(client, app):
    serve(app["monkeypatch"], release())
    d = client.get(reverse("desktop_update")).json()
    assert d["update"] and d["version"] == "1.0.3" and d["can_install"] and not d["snoozed"]
    assert d["notes"][1] == "Billing tab with PDF vouchers." and "sha256" not in d and "asset_url" not in d
    client.post(reverse("desktop_update_later"), {"version": "1.0.3"})
    assert client.get(reverse("desktop_update")).json()["snoozed"]


def test_download_check_and_install_silently(client, app):
    serve(app["monkeypatch"], release())
    client.get(reverse("desktop_update"))
    assert client.post(reverse("desktop_update_start")).json()["state"] in ("downloading", "ready")
    assert wait_for("ready") == "ready"
    s = client.get(reverse("desktop_update_status")).json()
    assert s["percent"] == 100 and "path" not in s
    r = client.post(reverse("desktop_update_install")).json()
    assert r["ok"]
    args = app["started"][0]
    assert args[0].endswith("QualResearcher-Setup-1.0.3.exe") and "/VERYSILENT" in args and "/SUPPRESSMSGBOXES" in args
    time.sleep(1.7)
    assert app["quits"] == [1]  # the app closes so the installer can replace it


def test_wrong_checksum_is_never_run(client, app):
    serve(app["monkeypatch"], release(digest="sha256:" + "0" * 64))
    client.get(reverse("desktop_update"))
    client.post(reverse("desktop_update_start"))
    assert wait_for("ready") == "failed"
    assert "checksum" in client.get(reverse("desktop_update_status")).json()["error"]
    assert client.post(reverse("desktop_update_install")).status_code == 400
    assert not app["started"] and not list((updater.updates_dir()).glob("*.exe"))


def test_not_while_a_transcription_runs(client, app):
    serve(app["monkeypatch"], release())
    client.get(reverse("desktop_update"))
    client.post(reverse("desktop_update_start"))
    wait_for("ready")
    runner.RUNNING.add(999)
    try:
        assert client.get(reverse("desktop_update")).json()["busy"]
        r = client.post(reverse("desktop_update_install"))
        assert r.status_code == 409 and "running" in r.json()["error"]
    finally:
        runner.RUNNING.discard(999)
    assert not app["started"]


def test_only_github_downloads_and_fallback_page(client, app):
    serve(app["monkeypatch"], release(url="https://evil.example.com/setup.exe"))
    d = client.get(reverse("desktop_update")).json()
    assert d["can_install"] is False and d["url"].endswith("v1.0.3")  # the pop-up shows the download page
    assert client.post(reverse("desktop_update_start")).json()["state"] == "failed"


def test_check_again_from_settings(client, app):
    serve(app["monkeypatch"], {"tag_name": "v1.0.2", "assets": []})
    assert client.get(reverse("desktop_update")).json() == {"update": False}
    serve(app["monkeypatch"], release())
    assert client.get(reverse("desktop_update")).json() == {"update": False}  # cached for this start
    assert client.get(reverse("desktop_update") + "?fresh=1").json()["update"]
