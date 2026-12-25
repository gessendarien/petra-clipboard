#!/usr/bin/env python3
import sys
import os
import argparse
import faulthandler
import socket
import threading
from pathlib import Path
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon
from PyQt6.QtCore import QObject, QSize, Qt, QTimer, pyqtSignal
from window import PetraClipboard


class _SocketCommandBridge(QObject):
    """Thread-safe bridge from the single-instance Unix socket thread to Qt's GUI thread."""

    show_requested = pyqtSignal()
    toggle_requested = pyqtSignal()


# Socket path for single-instance communication.
# Inside Flatpak, $XDG_RUNTIME_DIR/app/$FLATPAK_ID is the directory shared
# between all instances of the app (needed for `flatpak run ... --toggle`).
def _socket_dir():
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR', '/tmp')
    flatpak_id = os.environ.get('FLATPAK_ID')
    if flatpak_id:
        app_dir = os.path.join(runtime_dir, 'app', flatpak_id)
        if os.path.isdir(app_dir):
            return app_dir
    return runtime_dir


SOCKET_PATH = os.path.join(_socket_dir(), 'petra-clipboard.sock')


def send_command(cmd='SHOW'):
    """Try to send a command to an already-running instance.
    Returns True if the command was sent successfully."""
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(2)
        client.connect(SOCKET_PATH)
        client.sendall(cmd.encode('utf-8'))
        client.close()
        return True
    except (ConnectionRefusedError, FileNotFoundError, OSError):
        return False


def start_socket_server(window):
    """Start a Unix socket server that listens for commands from new instances."""
    # Clean up stale socket
    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)

    bridge = _SocketCommandBridge(window)
    bridge.show_requested.connect(window.show_window, Qt.ConnectionType.QueuedConnection)
    bridge.toggle_requested.connect(window._handle_shortcut_toggle, Qt.ConnectionType.QueuedConnection)
    window._socket_bridge = bridge

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(SOCKET_PATH)
    server.listen(1)
    server.settimeout(1)  # Allow periodic checks for app exit

    def listen():
        while True:
            try:
                conn, _ = server.accept()
                data = conn.recv(1024).decode('utf-8', errors='ignore')
                conn.close()
                if data == 'SHOW':
                    bridge.show_requested.emit()
                elif data == 'TOGGLE':
                    bridge.toggle_requested.emit()
            except socket.timeout:
                continue
            except OSError:
                break

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()
    return server


def _fix_flatpak_x11_hidpi_cursor():
    """Scale unscaled XCURSOR_SIZE inside Flatpak X11 HiDPI sessions."""
    try:
        if not (os.environ.get('FLATPAK_ID') or Path('/.flatpak-info').exists()):
            return
        if os.environ.get('WAYLAND_DISPLAY') or not os.environ.get('DISPLAY'):
            return
        raw_size = os.environ.get('XCURSOR_SIZE')
        if not raw_size:
            return
        base_size = int(raw_size)
        if base_size <= 0 or base_size > 32:
            return

        import ctypes
        libx11 = ctypes.CDLL('libX11.so.6')
        libx11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        libx11.XOpenDisplay.restype = ctypes.c_void_p
        libx11.XResourceManagerString.argtypes = [ctypes.c_void_p]
        libx11.XResourceManagerString.restype = ctypes.c_char_p
        libx11.XCloseDisplay.argtypes = [ctypes.c_void_p]

        dpy = libx11.XOpenDisplay(None)
        if not dpy:
            return
        try:
            res = libx11.XResourceManagerString(dpy)
            text = res.decode('utf-8', errors='ignore') if res else ''
        finally:
            libx11.XCloseDisplay(dpy)

        xft_dpi = None
        for line in text.splitlines():
            if ':' not in line:
                continue
            key, val = line.split(':', 1)
            key = key.strip()
            if key == 'Xcursor.size':
                return
            if key == 'Xft.dpi':
                xft_dpi = float(val.strip())

        if xft_dpi and xft_dpi > 96.0:
            scaled = int(round(base_size * (xft_dpi / 96.0)))
            os.environ['XCURSOR_SIZE'] = str(max(base_size, scaled))
    except Exception:
        pass


def main():
    print("Petra Clipboard v0.1.5")
    # Enable faulthandler so Python prints stack traces on crashes (SIGSEGV)
    try:
        faulthandler.enable()
    except Exception:
        pass
    
    # Parse command line arguments
    parser = argparse.ArgumentParser(description='Petra Clipboard Manager')
    parser.add_argument('--hidden', action='store_true', 
                        help='Start with hidden window (for autostart)')
    parser.add_argument('--toggle', action='store_true', 
                        help='Toggle window visibility (for shortcut)')
    parser.add_argument('--manual-paste', action='store_true',
                        help='Force manual-paste mode (shows copied toast instead of auto-paste)')
    parser.add_argument('--standalone', action='store_true',
                        help='Run without single-instance socket or shortcut registration (for testing)')
    args = parser.parse_args()

    if args.manual_paste:
        os.environ['PETRA_MANUAL_PASTE'] = '1'
    if args.standalone:
        os.environ['PETRA_STANDALONE'] = '1'
    
    # Single-instance check: try to connect to an existing instance
    if not args.standalone:
        cmd_to_send = 'TOGGLE' if args.toggle else 'SHOW'
        if send_command(cmd_to_send):
            print(f"Petra is already running. Sending {cmd_to_send} command.")
            sys.exit(0)
    
    _fix_flatpak_x11_hidpi_cursor()
    app = QApplication(sys.argv)
    # Important: Do not close application when window is closed (it is minimized)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle('Fusion')
    
    # Set application icon BEFORE configuring name
    # This is important for some desktop environments to detect it correctly
    icon = QIcon()
    icon_base = Path(__file__).parent.parent / "icons"
    flatpak_base = Path("/app/share/icons/hicolor")
    
    # Add multiple icon sizes for better compatibility.
    # Use QPixmap to force Qt to embed actual pixel data in _NET_WM_ICON,
    # which prevents blurry icons when the WM/panel can't resolve file paths
    # (e.g. paths inside AppImage mounts or Flatpak sandboxes).
    from PyQt6.QtGui import QPixmap
    icon_sizes = [16, 32, 48, 64, 128, 256, 512]
    icon_loaded = False
    
    # First try loading from local development folder
    for size in icon_sizes:
        png_path = icon_base / f"petra-{size}.png"
        if png_path.exists():
            pixmap = QPixmap(str(png_path))
            if not pixmap.isNull():
                icon.addPixmap(pixmap)
                icon_loaded = True
    
    # If no specific sizes found, use general PNG or SVG
    if not icon_loaded:
        if (icon_base / "petra.png").exists():
            pixmap = QPixmap(str(icon_base / "petra.png"))
            if not pixmap.isNull():
                icon.addPixmap(pixmap)
                icon_loaded = True
        elif (icon_base / "petra.svg").exists():
            icon.addFile(str(icon_base / "petra.svg"))
            icon_loaded = True
    
    # If not found locally, search in Flatpak paths
    if not icon_loaded:
        flatpak_paths = [
            flatpak_base / "scalable/apps/io.github.gessendarien.petra-clipboard.svg",
            flatpak_base / "512x512/apps/io.github.gessendarien.petra-clipboard.png",
        ]
        for fpath in flatpak_paths:
            if fpath.exists():
                pixmap = QPixmap(str(fpath))
                if not pixmap.isNull():
                    icon.addPixmap(pixmap)
                else:
                    icon.addFile(str(fpath))
                icon_loaded = True
                break
    
    # Set the icon in the application
    if icon_loaded:
        app.setWindowIcon(icon)
    
    # Set application name and desktop file for icon association
    # This is critical for the desktop system to show the correct icon
    app.setApplicationName("Petra")
    app.setApplicationDisplayName("Petra")
    app.setDesktopFileName("io.github.gessendarien.petra-clipboard")
    
    # Handle Ctrl+C correctly
    import signal
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    
    window = PetraClipboard()
    
    # Start socket server for single-instance communication
    sock_server = None if args.standalone else start_socket_server(window)
    
    # Clean up socket on exit
    def cleanup():
        if sock_server is None:
            return
        try:
            sock_server.close()
        except Exception:
            pass
        try:
            if os.path.exists(SOCKET_PATH):
                os.unlink(SOCKET_PATH)
        except Exception:
            pass
    
    app.aboutToQuit.connect(cleanup)
    
    # Only show window if not started with --hidden
    if not args.hidden:
        window.show_window()
    
    sys.exit(app.exec())


if __name__ == '__main__':
    main()