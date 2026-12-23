"""Update the installed app from inside it: find the newest release on GitHub, download its
installer in the background, check it, then run it silently. The installer closes this app,
replaces the program files (transcripts, keys and settings are elsewhere and stay) and opens
the new version.

Only ever downloads the .exe attached to the latest release of settings.GITHUB_REPO, and only
runs it when its SHA-256 matches the digest GitHub publishes for that file."""
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from django.conf import settings

log = logging.getLogger(__name__)

API = "https://api.github.com/repos/{repo}/releases/latest"
ALLOWED_HOSTS = ("https://github.com/", "https://objects.githubusercontent.com/",
                 "https://release-assets.githubusercontent.com/")
INSTALLER_FLAGS = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS"]

_lock = threading.Lock()
_latest: dict = {}      # what GitHub said, fetched once per app start
_snoozed: set = set()   # versions the user said "Later" to (until the app is opened again)
_download: dict = {"state": "idle"}  # idle | downloading | ready | failed


def version_tuple(v: str):
    try:
        return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)
    except ValueError:
        return (0,)


def whats_new(body: str, version: str) -> list[str]:
    """The bullet points under '### What's new in <version>' in the release notes, as plain text."""
    lines, inside = [], False
    for raw in (body or "").splitlines():
        line = raw.strip()
        if line.startswith("#"):
            if inside:
                break
            inside = version in line and "new" in line.lower()
            continue
        if inside and line.startswith(("- ", "* ")):
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line[2:])  # [text](link) → text
            lines.append(re.sub(r"[*_`]+", "", text).strip())
    return lines[:8]


def _fetch_latest() -> dict:
    req = urllib.request.Request(API.format(repo=settings.GITHUB_REPO),
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "Scribeloom"})
    with urllib.request.urlopen(req, timeout=6) as resp:  # noqa: S310 — fixed https URL
        return json.loads(resp.read().decode("utf-8"))


def windows_app() -> bool:
    """Only the installed Windows app can update itself; anywhere else the pop-up links to the download page."""
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def check() -> dict:
    """{"update": bool, "version", "url", "notes", "can_install", "snoozed"} — cached per app start."""
    if not settings.GITHUB_REPO:
        return {"update": False}
    with _lock:
        if "result" not in _latest:
            result = {"update": False}
            try:
                data = _fetch_latest()
                version = (data.get("tag_name") or "").lstrip("vV")
                if version_tuple(version) > version_tuple(settings.APP_VERSION):
                    exe = next((a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".exe")), None)
                    digest = (exe or {}).get("digest") or ""
                    result = {
                        "update": True, "version": version, "url": data.get("html_url", ""),
                        "notes": whats_new(data.get("body", ""), version),
                        "asset_url": (exe or {}).get("browser_download_url", ""),
                        "asset_name": (exe or {}).get("name", ""),
                        "size": int((exe or {}).get("size") or 0),
                        "sha256": digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else "",
                    }
            except Exception as exc:  # offline, rate-limited … just say nothing
                log.info("Update check skipped: %s", exc)
            _latest["result"] = result
        result = dict(_latest["result"])
    if result.get("update"):
        result["can_install"] = bool(windows_app() and result["asset_url"]
                                     and result["asset_url"].startswith(ALLOWED_HOSTS) and result["sha256"])
        result["snoozed"] = result["version"] in _snoozed
    return {k: v for k, v in result.items() if k not in ("asset_url", "sha256")}


def forget():
    """Ask GitHub again next time (the "Check for updates" button)."""
    with _lock:
        _latest.clear()


def snooze(version: str):
    _snoozed.add(version)


def updates_dir() -> Path:
    folder = Path(settings.DATA_DIR) / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def status() -> dict:
    d = dict(_download)
    d.pop("path", None)
    if d.get("total"):
        d["percent"] = min(100, int(d.get("done", 0) * 100 / d["total"]))
    return d


def start_download() -> dict:
    """Start downloading the new installer in the background (once)."""
    with _lock:
        info = _latest.get("result") or {}
        if not info.get("update") or not info.get("asset_url") or not info.get("sha256"):
            return {"state": "failed", "error": "No installer to download. Use the download page instead."}
        if not info["asset_url"].startswith(ALLOWED_HOSTS):
            return {"state": "failed", "error": "Unexpected download address."}
        if _download.get("state") in ("downloading", "ready") and _download.get("version") == info["version"]:
            return status()
        _download.clear()
        _download.update(state="downloading", version=info["version"], done=0, total=info.get("size", 0))
    threading.Thread(target=_download_worker, args=(info,), name="update-download", daemon=True).start()
    return status()


def _download_worker(info: dict):
    target = updates_dir() / (Path(info.get("asset_name") or "").name or f"Scribeloom-Setup-{info['version']}.exe")
    part = target.with_suffix(".part")
    sha = hashlib.sha256()
    try:
        req = urllib.request.Request(info["asset_url"], headers={"User-Agent": "Scribeloom",
                                                                 "Accept": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=30) as resp, open(part, "wb") as out:  # noqa: S310
            if not resp.geturl().startswith(ALLOWED_HOSTS):
                raise ValueError("the download was sent somewhere unexpected")
            total = int(resp.headers.get("Content-Length") or info.get("size") or 0)
            _download["total"] = total
            while chunk := resp.read(256 * 1024):
                out.write(chunk)
                sha.update(chunk)
                _download["done"] = _download.get("done", 0) + len(chunk)
        if sha.hexdigest() != info["sha256"]:
            raise ValueError("the downloaded file is not the one GitHub published (checksum differs)")
        part.replace(target)
        _download.update(state="ready", path=str(target))
        log.info("Update %s downloaded to %s", info["version"], target)
    except Exception as exc:
        log.warning("Update download failed: %s", exc)
        part.unlink(missing_ok=True)
        _download.update(state="failed", error=str(exc))


def _quit():
    os._exit(0)


def install() -> dict:
    """Run the downloaded installer silently and close this app so it can be replaced."""
    if _download.get("state") != "ready" or not _download.get("path"):
        return {"ok": False, "error": "The update has not finished downloading."}
    path = Path(_download["path"])
    info = _latest.get("result") or {}
    sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""
    if not sha or sha != info.get("sha256"):  # checked again right before it runs
        _download.update(state="failed", error="The downloaded installer is missing or changed. Download it again.")
        return {"ok": False, "error": _download["error"]}
    flags = INSTALLER_FLAGS + [f"/LOG={updates_dir() / 'install.log'}"]
    # detached, so the installer keeps running after this app has closed
    creation = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(path), *flags], creationflags=creation, close_fds=True)  # noqa: S603
    log.info("Installer started for %s; closing the app", info.get("version"))
    timer = threading.Timer(1.5, _quit)  # let the page get its answer first
    timer.daemon = True
    timer.start()
    return {"ok": True}


def clean_old_installers():
    """Delete installers left from earlier updates (called at app start)."""
    try:
        for f in [*updates_dir().glob("QualResearcher-Setup-*"), *updates_dir().glob("Scribeloom-Setup-*")]:
            if time.time() - f.stat().st_mtime > 3600:
                f.unlink(missing_ok=True)
    except OSError:
        pass
