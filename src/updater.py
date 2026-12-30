"""
Petra Clipboard – Auto-update module.

Provides version checking against GitHub Releases and downloading /
installing updates for the supported packaging formats (snap, flatpak,
appimage, deb).
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal


# ---------------------------------------------------------------------------
# APP_VERSION
# ---------------------------------------------------------------------------

def _read_version() -> str:
    """Read version from global-version.txt at the project root."""
    try:
        version_file = Path(__file__).parent.parent / "global-version.txt"
        if version_file.exists():
            return version_file.read_text().strip()
    except Exception:
        pass
    return "0.0.1"


APP_VERSION: str = _read_version()

GITHUB_API_URL = (
    "https://api.github.com/repos/gessendarien/petra-clipboard/releases/latest"
)
DEFAULT_FLATPAK_ID = "io.github.gessendarien.petra-clipboard"
FLATPAK_PORTAL_UPDATE_SENTINEL = "flatpak-update"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def detect_install_type() -> str:
    """Return 'snap' | 'flatpak' | 'appimage' | 'deb'."""
    if os.environ.get("SNAP") or os.environ.get("SNAP_NAME"):
        return "snap"
    if os.environ.get("FLATPAK_ID") or Path("/.flatpak-info").exists():
        return "flatpak"
    if os.environ.get("APPIMAGE") or ".AppImage" in (sys.executable or ""):
        return "appimage"
    return "deb"


def is_store_managed(install_type: str | None = None) -> bool:
    """Snap and Flatpak updates are handled by the store / package manager,
    never by Petra itself (Flathub policy)."""
    return (install_type or detect_install_type()) in ("snap", "flatpak")


def _github_release_data() -> dict | None:
    """Fetch the latest release JSON from GitHub. Returns *None* on error."""
    try:
        req = urllib.request.Request(
            GITHUB_API_URL,
            headers={"Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode())
    except Exception:
        return None


def fetch_latest_version() -> str | None:
    """Return the latest release tag (without leading 'v'), or *None*."""
    data = _github_release_data()
    if data and "tag_name" in data:
        tag = data["tag_name"]
        return tag.lstrip("v")
    return None


def fetch_release_asset_url(version: str, extension: str) -> str | None:
    """Return the browser_download_url of the asset ending in *extension*."""
    data = _github_release_data()
    if not data:
        return None
    for asset in data.get("assets", []):
        name = asset.get("name", "")
        if name.endswith(extension):
            return asset.get("browser_download_url")
    return None


def _fetch_release_asset_sha256(extension: str) -> str | None:
    """Return the SHA-256 digest published alongside the asset.

    Convention: a companion file ``<asset>.sha256`` contains the hex digest.
    If no such file exists we return *None* (skip verification).
    """
    data = _github_release_data()
    if not data:
        return None
    sha_ext = extension + ".sha256"
    for asset in data.get("assets", []):
        name = asset.get("name", "")
        if name.endswith(sha_ext):
            url = asset.get("browser_download_url")
            if url:
                try:
                    with urllib.request.urlopen(url, timeout=10) as resp:
                        return resp.read().decode().strip().split()[0]
                except Exception:
                    return None
    return None


def is_newer(remote: str, local: str) -> bool:
    """Compare two version strings segment-by-segment."""
    try:
        r = tuple(int(x) for x in remote.split("."))
        l = tuple(int(x) for x in local.split("."))
        return r > l
    except (ValueError, AttributeError):
        return False


# ---------------------------------------------------------------------------
# Download helper with progress
# ---------------------------------------------------------------------------

def _download_with_progress(url: str, dest: str, progress_cb=None) -> bool:
    """Download *url* to *dest*, calling *progress_cb(int 0-100)*.

    Returns True on success.
    """
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length", 0))
            downloaded = 0
            chunk_size = 8192
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb and total > 0:
                        progress_cb(int(downloaded * 100 / total))
            if progress_cb:
                progress_cb(100)
        return True
    except Exception:
        return False


def _verify_sha256(filepath: str, expected: str) -> bool:
    """Return True if the SHA-256 of *filepath* matches *expected*."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest().lower() == expected.lower()


# ---------------------------------------------------------------------------
# QThread workers
# ---------------------------------------------------------------------------

class UpdateChecker(QThread):
    """Background thread that checks for a newer release.

    - Native (.deb / AppImage / Snap): checks GitHub Releases API.
    - Flatpak: uses the official sandbox-native
      ``org.freedesktop.portal.Flatpak.CreateUpdateMonitor`` D-Bus portal
      (requires zero extra Flatpak permissions and zero network access).
    """

    update_available = pyqtSignal(str)
    no_update = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop_requested = False
        self._glib = None
        self._glib_loop = None

    def stop(self):
        """Stop any running Flatpak portal monitor loop cleanly."""
        self._stop_requested = True
        if self._glib is not None and self._glib_loop is not None:
            try:
                self._glib.g_main_loop_quit(self._glib_loop)
            except Exception:
                pass

    def _monitor_flatpak_portal(self):
        """Watch org.freedesktop.portal.Flatpak.UpdateMonitor for updates."""
        import ctypes
        import re

        try:
            glib = ctypes.CDLL("libglib-2.0.so.0")
            gio = ctypes.CDLL("libgio-2.0.so.0")
        except OSError:
            self.no_update.emit()
            return

        glib.g_main_context_new.argtypes = []
        glib.g_main_context_new.restype = ctypes.c_void_p
        glib.g_main_context_push_thread_default.argtypes = [ctypes.c_void_p]
        glib.g_main_context_pop_thread_default.argtypes = [ctypes.c_void_p]
        glib.g_main_context_unref.argtypes = [ctypes.c_void_p]
        glib.g_main_loop_new.argtypes = [ctypes.c_void_p, ctypes.c_int]
        glib.g_main_loop_new.restype = ctypes.c_void_p
        glib.g_main_loop_run.argtypes = [ctypes.c_void_p]
        glib.g_main_loop_quit.argtypes = [ctypes.c_void_p]
        glib.g_main_loop_unref.argtypes = [ctypes.c_void_p]
        glib.g_variant_type_new.argtypes = [ctypes.c_char_p]
        glib.g_variant_type_new.restype = ctypes.c_void_p
        glib.g_variant_type_free.argtypes = [ctypes.c_void_p]
        glib.g_variant_parse.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        glib.g_variant_parse.restype = ctypes.c_void_p
        glib.g_variant_print.argtypes = [ctypes.c_void_p, ctypes.c_int]
        glib.g_variant_print.restype = ctypes.c_void_p
        glib.g_variant_unref.argtypes = [ctypes.c_void_p]
        glib.g_free.argtypes = [ctypes.c_void_p]
        glib.g_error_free.argtypes = [ctypes.c_void_p]

        gio.g_bus_get_sync.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        gio.g_bus_get_sync.restype = ctypes.c_void_p
        gio.g_dbus_connection_call_sync.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
        ]
        gio.g_dbus_connection_call_sync.restype = ctypes.c_void_p
        gio.g_dbus_connection_signal_subscribe.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        gio.g_dbus_connection_signal_subscribe.restype = ctypes.c_uint
        gio.g_dbus_connection_signal_unsubscribe.argtypes = [ctypes.c_void_p, ctypes.c_uint]

        ctx = glib.g_main_context_new()
        glib.g_main_context_push_thread_default(ctx)
        loop = glib.g_main_loop_new(ctx, 0)
        self._glib = glib
        self._glib_loop = loop

        conn = None
        handle = None
        sub_id = 0
        found = [False]

        try:
            err = ctypes.c_void_p()
            conn = gio.g_bus_get_sync(2, None, ctypes.byref(err))  # G_BUS_TYPE_SESSION
            if err.value:
                glib.g_error_free(err)
                conn = None
            if not conn or self._stop_requested:
                self.no_update.emit()
                return

            sig_cb_type = ctypes.CFUNCTYPE(
                None,
                ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
                ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
            )

            def _on_update_available(_c, _sender, path, _iface, _name, params, _ud):
                if handle and path and path.decode("utf-8", "ignore") != handle:
                    return
                printed = ""
                if params:
                    p = glib.g_variant_print(params, 1)
                    if p:
                        printed = ctypes.string_at(p).decode("utf-8", "ignore")
                        glib.g_free(p)

                running_m = re.search(r"'running-commit':\s*<'([^']+)'>", printed)
                local_m = re.search(r"'local-commit':\s*<'([^']+)'>", printed)
                remote_m = re.search(r"'remote-commit':\s*<'([^']+)'>", printed)
                running = running_m.group(1) if running_m else ""
                local = local_m.group(1) if local_m else ""
                remote = remote_m.group(1) if remote_m else ""

                has_newer = (
                    (remote and remote != running)
                    or (local and local != running)
                    or (not running and not local and not remote)
                )
                if has_newer and not found[0]:
                    found[0] = True
                    self.update_available.emit(FLATPAK_PORTAL_UPDATE_SENTINEL)
                    glib.g_main_loop_quit(loop)

            cb_ref = sig_cb_type(_on_update_available)
            sub_id = gio.g_dbus_connection_signal_subscribe(
                conn,
                b"org.freedesktop.portal.Flatpak",
                b"org.freedesktop.portal.Flatpak.UpdateMonitor",
                b"UpdateAvailable",
                None,
                None,
                0,
                cb_ref,
                None,
                None,
            )

            vt = glib.g_variant_type_new(b"(a{sv})")
            params = glib.g_variant_parse(vt, b"({},)", None, None, None)
            glib.g_variant_type_free(vt)

            err = ctypes.c_void_p()
            res = gio.g_dbus_connection_call_sync(
                conn,
                b"org.freedesktop.portal.Flatpak",
                b"/org/freedesktop/portal/Flatpak",
                b"org.freedesktop.portal.Flatpak",
                b"CreateUpdateMonitor",
                params,
                None,
                0,
                5000,
                None,
                ctypes.byref(err),
            )
            if err.value:
                glib.g_error_free(err)
                res = None
            if not res:
                self.no_update.emit()
                return

            p = glib.g_variant_print(res, 1)
            if p:
                out_str = ctypes.string_at(p).decode("utf-8", "ignore")
                glib.g_free(p)
                m = re.search(r"'([^']+)'", out_str)
                if m:
                    handle = m.group(1)
            glib.g_variant_unref(res)

            if not handle or self._stop_requested:
                self.no_update.emit()
                return

            # Block idle on D-Bus until UpdateAvailable fires or app exits
            glib.g_main_loop_run(loop)
        except Exception:
            pass
        finally:
            if conn and sub_id:
                try:
                    gio.g_dbus_connection_signal_unsubscribe(conn, sub_id)
                except Exception:
                    pass
            if conn and handle:
                try:
                    err = ctypes.c_void_p()
                    res = gio.g_dbus_connection_call_sync(
                        conn,
                        b"org.freedesktop.portal.Flatpak",
                        handle.encode("utf-8"),
                        b"org.freedesktop.portal.Flatpak.UpdateMonitor",
                        b"Close",
                        None,
                        None,
                        0,
                        2000,
                        None,
                        ctypes.byref(err),
                    )
                    if err.value:
                        glib.g_error_free(err)
                    if res:
                        glib.g_variant_unref(res)
                except Exception:
                    pass
            self._glib_loop = None
            self._glib = None
            try:
                glib.g_main_loop_unref(loop)
                glib.g_main_context_pop_thread_default(ctx)
                glib.g_main_context_unref(ctx)
            except Exception:
                pass

    def run(self):
        if detect_install_type() == "flatpak":
            self._monitor_flatpak_portal()
            return

        latest = fetch_latest_version()
        if latest and is_newer(latest, APP_VERSION):
            self.update_available.emit(latest)
        else:
            self.no_update.emit()


class UpdateDownloader(QThread):
    """Download and install an update in the background."""

    progress = pyqtSignal(int)       # 0-100
    finished = pyqtSignal(bool, str)  # (success, message)

    ERRORS = {
        "es": {
            "unsupported": "Tipo de instalación no soportado",
            "flatpak_managed": (
                "Las actualizaciones de Flatpak se gestionan desde tu tienda de "
                "software o con 'flatpak update'."
            ),
            "appimage_not_found": "No se encontró el archivo .AppImage",
            "deb_not_found": "No se encontró el archivo .deb",
            "download_failed": "Error al descargar el archivo",
            "sha256_failed": "Verificación SHA256 fallida",
            "appimage_replace_failed": "Error al reemplazar AppImage: {error}",
            "deb_install_failed": "Error al instalar .deb",
            "timeout": "Tiempo de espera agotado",
        },
        "en": {
            "unsupported": "Unsupported installation type",
            "flatpak_managed": (
                "Flatpak updates are managed from your software manager "
                "or with 'flatpak update'."
            ),
            "appimage_not_found": ".AppImage file not found",
            "deb_not_found": ".deb file not found",
            "download_failed": "Error downloading the file",
            "sha256_failed": "SHA-256 verification failed",
            "appimage_replace_failed": "Error replacing AppImage: {error}",
            "deb_install_failed": "Error installing .deb",
            "timeout": "Request timed out",
        },
    }

    def __init__(self, version: str, install_type: str, parent=None, lang: str = "es"):
        super().__init__(parent)
        self.version = version
        self.install_type = install_type
        self._err = self.ERRORS.get(lang, self.ERRORS["es"])

    def run(self):
        try:
            if self.install_type == "flatpak":
                self._update_flatpak()
            elif self.install_type == "appimage":
                self._update_appimage()
            elif self.install_type == "deb":
                self._update_deb()
            else:
                self.finished.emit(False, self._err["unsupported"])
        except Exception as e:
            self.finished.emit(False, str(e))

    # -- flatpak -----------------------------------------------------------
    def _update_flatpak(self):
        # Flathub policy: sandboxed apps must not update themselves.
        self.finished.emit(False, self._err["flatpak_managed"])

    # -- appimage ----------------------------------------------------------
    def _update_appimage(self):
        url = fetch_release_asset_url(self.version, ".AppImage")
        if not url:
            self.finished.emit(False, self._err["appimage_not_found"])
            return

        dest = os.environ.get("APPIMAGE", sys.executable)
        dest_path = Path(dest)
        staged_path = None
        try:
            # Stage the download in the same directory as the running AppImage so
            # os.replace() performs an atomic same-filesystem rename (avoids
            # ETXTBSY / Errno 26 when /tmp is on a different mount such as tmpfs).
            fd, staged_path = tempfile.mkstemp(
                dir=str(dest_path.parent),
                prefix=f".{dest_path.name}.",
                suffix=".tmp",
            )
            os.close(fd)

            ok = _download_with_progress(url, staged_path, self.progress.emit)
            if not ok:
                self.finished.emit(False, self._err["download_failed"])
                return

            # SHA-256 verification
            expected_sha = _fetch_release_asset_sha256(".AppImage")
            if expected_sha:
                if not _verify_sha256(staged_path, expected_sha):
                    self.finished.emit(False, self._err["sha256_failed"])
                    return

            os.chmod(
                staged_path,
                stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH,  # 755
            )
            # Preserve the user's chosen filename via atomic rename
            os.replace(staged_path, str(dest_path))
            staged_path = None
            self.finished.emit(True, "")
        except Exception as e:
            self.finished.emit(False, self._err["appimage_replace_failed"].format(error=e))
        finally:
            if staged_path and os.path.exists(staged_path):
                try:
                    os.unlink(staged_path)
                except OSError:
                    pass

    # -- deb ---------------------------------------------------------------
    def _update_deb(self):
        url = fetch_release_asset_url(self.version, ".deb")
        if not url:
            self.finished.emit(False, self._err["deb_not_found"])
            return

        tmp_path = "/tmp/petra-update.deb"
        ok = _download_with_progress(url, tmp_path, self.progress.emit)
        if not ok:
            self.finished.emit(False, self._err["download_failed"])
            return

        # SHA-256 verification
        expected_sha = _fetch_release_asset_sha256(".deb")
        if expected_sha:
            if not _verify_sha256(tmp_path, expected_sha):
                self.finished.emit(False, self._err["sha256_failed"])
                return

        try:
            result = subprocess.run(
                ["pkexec", "dpkg", "-i", tmp_path],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.progress.emit(100)
            if result.returncode == 0:
                self.finished.emit(True, "")
            elif result.returncode in (126, 127):
                # User cancelled pkexec authentication
                self.finished.emit(False, "cancelled")
            else:
                self.finished.emit(False, result.stderr or self._err["deb_install_failed"])
        except subprocess.TimeoutExpired:
            self.finished.emit(False, self._err["timeout"])

