import ctypes
import json
import os
import re
import subprocess
import threading
import uuid
from display_detector import DisplayDetector


# XKB keysyms for org.freedesktop.portal.RemoteDesktop.NotifyKeyboardKeysym
_XKB_KEYSYMS = {
    'ctrl': 0xffe3, 'control': 0xffe3,
    'shift': 0xffe1,
    'alt': 0xffe9,
    'super': 0xffeb, 'logo': 0xffeb,
    'tab': 0xff09,
    'v': 0x0076,
    'insert': 0xff63,
}

# Linux input-event keycodes used by ydotool >= 1.0 ("<code>:<1|0>")
_YDOTOOL_KEYCODES = {
    'ctrl': 29, 'control': 29,
    'shift': 42,
    'alt': 56,
    'super': 125, 'logo': 125,
    'tab': 15,
    'v': 47,
    'insert': 110,
}

# wtype modifier names
_WTYPE_MODIFIERS = {
    'ctrl': 'ctrl', 'control': 'ctrl',
    'shift': 'shift',
    'alt': 'alt',
    'super': 'logo', 'logo': 'logo',
}


def _escape_gvariant_str(value: str) -> str:
    """Escape a Python string for embedding inside a GVariant single-quoted literal."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


class _WaylandPortalKeyboard:
    """Wayland keyboard injection via org.freedesktop.portal.RemoteDesktop.

    Uses libglib-2.0.so.0 / libgio-2.0.so.0 directly via ctypes (same pattern as
    _PortalGlobalShortcuts) so D-Bus uint32/int32/objectpath signatures match
    the xdg-desktop-portal spec strictly without extra Python dependencies.
    """

    PORTAL_BUS = b"org.freedesktop.portal.Desktop"
    PORTAL_PATH = b"/org/freedesktop/portal/desktop"
    PORTAL_IFACE = b"org.freedesktop.portal.RemoteDesktop"
    REQ_IFACE = b"org.freedesktop.portal.Request"
    SESSION_IFACE = b"org.freedesktop.portal.Session"

    DEVICE_KEYBOARD = 1
    PERSIST_UNTIL_REVOKED = 2

    def __init__(self):
        self._glib = None
        self._gio = None
        self._conn = None
        self._ctx = None
        self._loop = None
        self._thread = None
        self._session_handle = None
        self._active = False
        self._starting = False
        self._portal_version = 0
        self._sub_ids = []
        self._callbacks = []
        self._lock = threading.Lock()
        self._on_closed = None
        self._load_libs()

    def _load_libs(self):
        try:
            glib = ctypes.CDLL("libglib-2.0.so.0")
            gio = ctypes.CDLL("libgio-2.0.so.0")
        except OSError:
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
        gio.g_dbus_connection_get_unique_name.argtypes = [ctypes.c_void_p]
        gio.g_dbus_connection_get_unique_name.restype = ctypes.c_char_p
        gio.g_dbus_connection_call_sync.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
        ]
        gio.g_dbus_connection_call_sync.restype = ctypes.c_void_p
        gio.g_dbus_connection_signal_subscribe.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        gio.g_dbus_connection_signal_subscribe.restype = ctypes.c_uint
        gio.g_dbus_connection_signal_unsubscribe.argtypes = [ctypes.c_void_p, ctypes.c_uint]

        self._glib = glib
        self._gio = gio

    def _parse_variant(self, sig_bytes, text_str):
        vtype = self._glib.g_variant_type_new(sig_bytes)
        err = ctypes.c_void_p()
        var = self._glib.g_variant_parse(
            vtype, text_str.encode("utf-8"), None, None, ctypes.byref(err)
        )
        self._glib.g_variant_type_free(vtype)
        if err.value:
            self._glib.g_error_free(err)
            return None
        return var

    def _print_variant(self, var_ptr):
        if not var_ptr:
            return ""
        raw_ptr = self._glib.g_variant_print(var_ptr, 0)
        if not raw_ptr:
            return ""
        try:
            return ctypes.string_at(raw_ptr).decode("utf-8", errors="replace")
        finally:
            self._glib.g_free(raw_ptr)

    def _ensure_conn(self):
        if self._conn:
            return True
        if not self._glib or not self._gio:
            return False
        err = ctypes.c_void_p()
        conn = self._gio.g_bus_get_sync(2, None, ctypes.byref(err))  # G_BUS_TYPE_SESSION = 2
        if err.value:
            self._glib.g_error_free(err)
            return False
        if not conn:
            return False
        self._conn = conn
        return True

    def _dbus_call(self, path, iface, method, sig_bytes=None, text_str=None, timeout_ms=5000):
        if not self._conn:
            return None
        params = self._parse_variant(sig_bytes, text_str) if sig_bytes else None
        if sig_bytes and not params:
            return None
        err = ctypes.c_void_p()
        res = self._gio.g_dbus_connection_call_sync(
            self._conn,
            self.PORTAL_BUS,
            path,
            iface,
            method,
            params,
            None,
            0,
            timeout_ms,
            None,
            ctypes.byref(err),
        )
        if err.value:
            self._glib.g_error_free(err)
            return None
        return res

    @property
    def is_active(self) -> bool:
        return bool(self._active and self._session_handle and self._conn)

    def is_available(self) -> bool:
        """Return True if org.freedesktop.portal.RemoteDesktop is exposed."""
        if not self._ensure_conn():
            return False
        res = self._dbus_call(
            self.PORTAL_PATH,
            b"org.freedesktop.DBus.Properties",
            b"Get",
            b"(ss)",
            "('org.freedesktop.portal.RemoteDesktop', 'version')",
            timeout_ms=2000,
        )
        if not res:
            return False
        printed = self._print_variant(res)
        self._glib.g_variant_unref(res)
        m = re.search(r"(\d+)", printed)
        if m:
            self._portal_version = int(m.group(1))
            return self._portal_version >= 1
        return False

    def start(self, restore_token=None, on_ready=None, on_closed=None):
        """Start the RemoteDesktop keyboard session asynchronously."""
        with self._lock:
            if self._active:
                if on_ready:
                    on_ready(True, restore_token)
                return True
            if self._starting:
                return True
            self._starting = True
            self._on_closed = on_closed

        if not self.is_available():
            with self._lock:
                self._starting = False
            if on_ready:
                on_ready(False, None)
            return False

        self._thread = threading.Thread(
            target=self._run_session_loop,
            args=(restore_token, on_ready),
            daemon=True,
        )
        self._thread.start()
        return True

    def _run_session_loop(self, restore_token, on_ready):
        ctx = self._glib.g_main_context_new()
        self._ctx = ctx
        self._glib.g_main_context_push_thread_default(ctx)
        loop = self._glib.g_main_loop_new(ctx, 0)
        self._loop = loop

        sig_cb_type = ctypes.CFUNCTYPE(
            None,
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
        )

        unique_raw = self._gio.g_dbus_connection_get_unique_name(self._conn)
        if not unique_raw:
            self._finish_failed(on_ready)
            return
        sender = unique_raw.decode("utf-8").lstrip(":").replace(".", "_")

        state = {"finished": False}

        def _notify_ready(ok, token=None):
            if state["finished"]:
                return
            state["finished"] = True
            with self._lock:
                self._starting = False
                self._active = bool(ok)
            if on_ready:
                try:
                    on_ready(bool(ok), token)
                except Exception:
                    pass
            if not ok and self._loop:
                self._glib.g_main_loop_quit(self._loop)

        def _subscribe_once(iface, signal_name, obj_path, handler):
            sub_holder = [0]

            def _wrapped(_c, _s, _p, _i, _sig, params, _ud):
                if sub_holder[0]:
                    try:
                        self._gio.g_dbus_connection_signal_unsubscribe(self._conn, sub_holder[0])
                        if sub_holder[0] in self._sub_ids:
                            self._sub_ids.remove(sub_holder[0])
                    except Exception:
                        pass
                    sub_holder[0] = 0
                handler(self._print_variant(params))

            cb = sig_cb_type(_wrapped)
            self._callbacks.append(cb)
            sub_id = self._gio.g_dbus_connection_signal_subscribe(
                self._conn,
                self.PORTAL_BUS,
                iface,
                signal_name,
                obj_path,
                None,
                0,
                cb,
                None,
                None,
            )
            sub_holder[0] = sub_id
            if sub_id:
                self._sub_ids.append(sub_id)
            return sub_id

        def _parse_response_code(text):
            m = re.match(r"^\(\s*(?:uint32\s+)?(\d+)\s*,", text.strip())
            return int(m.group(1)) if m else 2

        # Step 3: Start
        def _do_start(session_handle):
            start_token = f"petra_rd_start_{uuid.uuid4().hex[:10]}"
            start_req_path = f"/org/freedesktop/portal/desktop/request/{sender}/{start_token}".encode("utf-8")

            def _on_start_resp(text):
                code = _parse_response_code(text)
                if code != 0:
                    self._close_session_object()
                    _notify_ready(False, None)
                    return

                # Verify keyboard device bit (1) if devices field is present
                dev_m = re.search(r"'devices'\s*:\s*<(?:uint32\s+)?(\d+)>", text)
                if dev_m and (int(dev_m.group(1)) & self.DEVICE_KEYBOARD) == 0:
                    self._close_session_object()
                    _notify_ready(False, None)
                    return

                tok_m = re.search(r"'restore_token'\s*:\s*<'([^']+)'>", text)
                new_token = tok_m.group(1) if tok_m else restore_token
                print("Wayland RemoteDesktop keyboard session active.")
                _notify_ready(True, new_token)

            _subscribe_once(self.REQ_IFACE, b"Response", start_req_path, _on_start_resp)
            sh_esc = _escape_gvariant_str(session_handle)
            res = self._dbus_call(
                self.PORTAL_PATH,
                self.PORTAL_IFACE,
                b"Start",
                b"(osa{sv})",
                f"(objectpath '{sh_esc}', '', {{'handle_token': <'{start_token}'>}})",
                timeout_ms=5000,
            )
            if not res:
                self._close_session_object()
                _notify_ready(False, None)
            else:
                self._glib.g_variant_unref(res)

        # Step 2: SelectDevices
        def _do_select_devices(session_handle):
            sel_token = f"petra_rd_sel_{uuid.uuid4().hex[:10]}"
            sel_req_path = f"/org/freedesktop/portal/desktop/request/{sender}/{sel_token}".encode("utf-8")

            def _on_select_resp(text):
                code = _parse_response_code(text)
                if code != 0:
                    self._close_session_object()
                    _notify_ready(False, None)
                    return
                _do_start(session_handle)

            _subscribe_once(self.REQ_IFACE, b"Response", sel_req_path, _on_select_resp)
            opts = [
                f"'handle_token': <'{sel_token}'>",
                f"'types': <uint32 {self.DEVICE_KEYBOARD}>",
            ]
            if self._portal_version >= 2:
                opts.append(f"'persist_mode': <uint32 {self.PERSIST_UNTIL_REVOKED}>")
                if restore_token:
                    rt_esc = _escape_gvariant_str(restore_token)
                    opts.append(f"'restore_token': <'{rt_esc}'>")
            sh_esc = _escape_gvariant_str(session_handle)
            res = self._dbus_call(
                self.PORTAL_PATH,
                self.PORTAL_IFACE,
                b"SelectDevices",
                b"(oa{sv})",
                f"(objectpath '{sh_esc}', {{{', '.join(opts)}}})",
                timeout_ms=5000,
            )
            if not res:
                self._close_session_object()
                _notify_ready(False, None)
            else:
                self._glib.g_variant_unref(res)

        # Step 1: CreateSession
        create_token = f"petra_rd_create_{uuid.uuid4().hex[:10]}"
        sess_token = f"petra_rd_sess_{uuid.uuid4().hex[:10]}"
        create_req_path = f"/org/freedesktop/portal/desktop/request/{sender}/{create_token}".encode("utf-8")

        def _on_create_resp(text):
            code = _parse_response_code(text)
            m = re.search(r"'session_handle'\s*:\s*<'([^']+)'>", text)
            if code != 0 or not m:
                _notify_ready(False, None)
                return
            session_handle = m.group(1)
            self._session_handle = session_handle

            # Listen for external Session::Closed (e.g. GNOME top-bar stop sharing)
            def _on_session_closed(_c, _s, _p, _i, _sig, _params, _ud):
                print("Wayland RemoteDesktop session closed by desktop.")
                with self._lock:
                    self._active = False
                    self._session_handle = None
                    cb_closed = self._on_closed
                if cb_closed:
                    try:
                        cb_closed()
                    except Exception:
                        pass
                if self._loop:
                    self._glib.g_main_loop_quit(self._loop)

            closed_cb = sig_cb_type(_on_session_closed)
            self._callbacks.append(closed_cb)
            sub_closed = self._gio.g_dbus_connection_signal_subscribe(
                self._conn,
                self.PORTAL_BUS,
                self.SESSION_IFACE,
                b"Closed",
                session_handle.encode("utf-8"),
                None,
                0,
                closed_cb,
                None,
                None,
            )
            if sub_closed:
                self._sub_ids.append(sub_closed)

            _do_select_devices(session_handle)

        _subscribe_once(self.REQ_IFACE, b"Response", create_req_path, _on_create_resp)
        res = self._dbus_call(
            self.PORTAL_PATH,
            self.PORTAL_IFACE,
            b"CreateSession",
            b"(a{sv})",
            f"({{'handle_token': <'{create_token}'>, 'session_handle_token': <'{sess_token}'>}},)",
            timeout_ms=5000,
        )
        if not res:
            _notify_ready(False, None)
        else:
            self._glib.g_variant_unref(res)
            self._glib.g_main_loop_run(loop)

        self._cleanup_loop_resources()

    def _finish_failed(self, on_ready):
        with self._lock:
            self._starting = False
            self._active = False
        if on_ready:
            try:
                on_ready(False, None)
            except Exception:
                pass
        self._cleanup_loop_resources()

    def _cleanup_loop_resources(self):
        for sid in list(self._sub_ids):
            try:
                if self._conn and self._gio:
                    self._gio.g_dbus_connection_signal_unsubscribe(self._conn, sid)
            except Exception:
                pass
        self._sub_ids.clear()
        self._callbacks.clear()
        if self._loop:
            try:
                self._glib.g_main_loop_unref(self._loop)
            except Exception:
                pass
            self._loop = None
        if self._ctx:
            try:
                self._glib.g_main_context_pop_thread_default(self._ctx)
                self._glib.g_main_context_unref(self._ctx)
            except Exception:
                pass
            self._ctx = None

    def _close_session_object(self):
        handle = self._session_handle
        self._session_handle = None
        if handle and self._conn:
            res = self._dbus_call(
                handle.encode("utf-8"),
                self.SESSION_IFACE,
                b"Close",
                None,
                None,
                timeout_ms=2000,
            )
            if res:
                self._glib.g_variant_unref(res)

    def send_key_combo(self, combo: str) -> bool:
        """Inject a key combination (e.g. 'ctrl+v', 'ctrl+shift+v') via NotifyKeyboardKeysym."""
        with self._lock:
            if not self._active or not self._session_handle or not self._conn:
                return False
            handle = self._session_handle

        keys = [k.strip().lower() for k in str(combo).split("+") if k.strip()]
        syms = [_XKB_KEYSYMS.get(k) for k in keys]
        if not syms or None in syms:
            return False

        sh_esc = _escape_gvariant_str(handle)
        sequence = [(sym, 1) for sym in syms] + [(sym, 0) for sym in reversed(syms)]
        for sym, key_state in sequence:
            res = self._dbus_call(
                self.PORTAL_PATH,
                self.PORTAL_IFACE,
                b"NotifyKeyboardKeysym",
                b"(oa{sv}iu)",
                f"(objectpath '{sh_esc}', {{}}, int32 {sym}, uint32 {key_state})",
                timeout_ms=2000,
            )
            if not res:
                # Session was likely revoked or closed externally
                with self._lock:
                    self._active = False
                    self._session_handle = None
                    cb_closed = self._on_closed
                if cb_closed:
                    try:
                        cb_closed()
                    except Exception:
                        pass
                return False
            self._glib.g_variant_unref(res)
        return True

    def close(self):
        """Close the portal session and stop the GLib loop cleanly."""
        with self._lock:
            self._active = False
            self._starting = False
        self._close_session_object()
        if self._loop and self._glib:
            try:
                self._glib.g_main_loop_quit(self._loop)
            except Exception:
                pass


class InputSimulator:
    """Multi-backend key simulation with a safe cascade.

    For every action the tools returned by
    ``DisplayDetector.get_key_simulation_chain()`` are tried in order until
    one succeeds. On Wayland, an optional user-enabled
    ``org.freedesktop.portal.RemoteDesktop`` session can provide direct paste
    even inside Flatpak/Snap sandboxes. If none is available or active, the
    action returns False silently and Petra uses manual paste mode (Ctrl+V).
    """

    def __init__(self):
        self.detector = DisplayDetector()
        self.display_server = self.detector.get_display_server()
        self.is_flatpak = self.detector.is_flatpak
        self._wayland_portal = None
        self._wayland_portal_supported = None
        if os.environ.get('PETRA_MANUAL_PASTE') == '1':
            self.key_chain = []
        else:
            self.key_chain = self.detector.get_key_simulation_chain()
        self.key_tool = self.key_chain[0] if self.key_chain else None
        if not self.key_chain:
            print("Auto-paste unavailable in this session: manual paste mode (Ctrl+V).")

    @property
    def auto_paste_available(self):
        if self._wayland_portal is not None and self._wayland_portal.is_active:
            return True
        return bool(self.key_chain)

    def is_wayland_portal_supported(self) -> bool:
        """Return True if Wayland RemoteDesktop portal is available in this session."""
        if self.display_server != 'wayland' or os.environ.get('PETRA_MANUAL_PASTE') == '1':
            return False
        if self._wayland_portal_supported is not None:
            return self._wayland_portal_supported
        probe = self._wayland_portal if self._wayland_portal is not None else _WaylandPortalKeyboard()
        self._wayland_portal_supported = bool(probe.is_available())
        return self._wayland_portal_supported

    def enable_wayland_portal(self, restore_token=None, on_ready=None, on_closed=None) -> bool:
        """Start a Wayland RemoteDesktop keyboard session (no-op on X11)."""
        if self.display_server != 'wayland' or os.environ.get('PETRA_MANUAL_PASTE') == '1':
            if on_ready:
                on_ready(False, None)
            return False
        if self._wayland_portal is None:
            self._wayland_portal = _WaylandPortalKeyboard()
        return self._wayland_portal.start(
            restore_token=restore_token,
            on_ready=on_ready,
            on_closed=on_closed,
        )

    def disable_wayland_portal(self):
        """Close any active Wayland RemoteDesktop session."""
        if self._wayland_portal is not None:
            self._wayland_portal.close()
            self._wayland_portal = None

    def close(self):
        """Release any portal resources before application exit."""
        self.disable_wayland_portal()

    def _run_command(self, cmd, timeout=5):
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if result.returncode != 0 and result.stderr:
                print(f"{cmd[0]}: {result.stderr.strip()}")
            return result.returncode == 0
        except FileNotFoundError:
            return False
        except subprocess.TimeoutExpired:
            print(f"Timeout running {cmd[0]}")
            return False
        except Exception as e:
            print(f"Error running {cmd[0]}: {e}")
            return False

    # ── Key combinations ───────────────────────────────────────────

    def simulate_key(self, key_combination):
        """Simulate a key combination like 'ctrl+v' or 'alt+Tab'."""
        if self.display_server == 'wayland' and self._wayland_portal is not None and self._wayland_portal.is_active:
            if self._wayland_portal.send_key_combo(key_combination):
                return True
        for tool in self.key_chain:
            handler = getattr(self, f'_key_{tool}', None)
            if handler and handler(key_combination):
                return True
        return False

    def _key_xdotool(self, combo):
        return self._run_command(['xdotool', 'key', '--clearmodifiers', combo])

    def _key_wtype(self, combo):
        keys = [k.strip() for k in combo.split('+') if k.strip()]
        if not keys:
            return False
        cmd = ['wtype']
        modifiers = [_WTYPE_MODIFIERS.get(k.lower(), k.lower()) for k in keys[:-1]]
        for mod in modifiers:
            cmd += ['-M', mod]
        cmd += ['-k', keys[-1]]
        for mod in reversed(modifiers):
            cmd += ['-m', mod]
        return self._run_command(cmd)

    def _key_ydotool(self, combo):
        keys = [k.strip().lower() for k in combo.split('+') if k.strip()]
        codes = [_YDOTOOL_KEYCODES.get(k) for k in keys]
        if not codes or None in codes:
            return False
        sequence = [f"{c}:1" for c in codes] + [f"{c}:0" for c in reversed(codes)]
        return self._run_command(['ydotool', 'key'] + sequence)

    # ── Typing text ────────────────────────────────────────────────

    def _type_text(self, text):
        for tool in self.key_chain:
            if tool == 'xdotool':
                cmd = ['xdotool', 'type', '--clearmodifiers', '--delay', '0', '--', text]
            elif tool == 'wtype':
                cmd = ['wtype', '--', text]
            elif tool == 'ydotool':
                cmd = ['ydotool', 'type', '--', text]
            else:
                continue
            if self._run_command(cmd, timeout=10):
                return True
        return False

    # ── Public actions ─────────────────────────────────────────────

    def simulate_paste(self):
        """Simulate Ctrl+V."""
        return self.simulate_key('ctrl+v')

    def simulate_terminal_paste(self):
        """Paste into a terminal by typing the clipboard text directly
        (avoids depending on Ctrl+Shift+V). On Wayland RemoteDesktop portal,
        sends Ctrl+Shift+V directly."""
        if self.display_server == 'wayland' and self._wayland_portal is not None and self._wayland_portal.is_active:
            if self._wayland_portal.send_key_combo('ctrl+shift+v'):
                return True
        if not self.key_chain:
            return False
        text = None
        try:
            from PyQt6.QtWidgets import QApplication
            text = QApplication.clipboard().text()
        except Exception:
            pass
        if text and self._type_text(text):
            return True
        return self.simulate_key('ctrl+shift+v')

    def simulate_alt_tab(self):
        return self.simulate_key('alt+Tab')

    # ── Window focus (best effort, X11 / Sway / Hyprland only) ─────

    def get_active_window(self):
        try:
            if self.display_server == 'x11' and self.detector.is_tool_available('xdotool'):
                result = subprocess.run(['xdotool', 'getactivewindow'],
                                        capture_output=True, text=True, timeout=2)
                if result.returncode == 0:
                    return result.stdout.strip() or None
            elif self.detector.is_tool_available('swaymsg'):
                result = subprocess.run(['swaymsg', '-t', 'get_tree'],
                                        capture_output=True, text=True, timeout=2)
                if result.returncode == 0:
                    def find_focused(node):
                        if node.get('focused'):
                            return node
                        for child in node.get('nodes', []) + node.get('floating_nodes', []):
                            found = find_focused(child)
                            if found:
                                return found
                        return None
                    focused = find_focused(json.loads(result.stdout))
                    return str(focused.get('id', '')) if focused else None
            elif self.detector.is_tool_available('hyprctl'):
                result = subprocess.run(['hyprctl', 'activewindow', '-j'],
                                        capture_output=True, text=True, timeout=2)
                if result.returncode == 0:
                    window = json.loads(result.stdout)
                    return str(window.get('address', '')) if window else None
        except Exception as e:
            print(f"Error getting active window: {e}")
        return None

    def activate_window(self, window_id):
        if not window_id:
            return False
        if self.display_server == 'x11' and self.detector.is_tool_available('xdotool'):
            return self._run_command(['xdotool', 'windowactivate', '--sync', window_id], timeout=2)
        if self.detector.is_tool_available('swaymsg'):
            return self._run_command(['swaymsg', f'[con_id={window_id}]', 'focus'], timeout=2)
        if self.detector.is_tool_available('hyprctl'):
            return self._run_command(['hyprctl', 'dispatch', 'focuswindow',
                                      f'address:{window_id}'], timeout=2)
        return False
