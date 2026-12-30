from PyQt6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QGridLayout, 
                             QSpinBox, QCheckBox, QPushButton, QWidget, QComboBox, QSizePolicy,
                             QProgressBar, QStackedWidget)
from PyQt6.QtCore import Qt, QSize, QTimer, QUrl, QObject, QRectF, pyqtSlot
from PyQt6.QtGui import QIcon, QDesktopServices, QPixmap, QPainter
from pathlib import Path
import math
import os
import sys
import uuid

# from widgets import ShortcutEdit
from themes_manager import ThemesManager


# Keep active D-Bus portal listeners alive until Response arrives
_active_portal_requests = set()


def get_autostart_path():
    """Get path to .desktop file in autostart (native installs)."""
    config_base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / ".config"))
    return config_base / "autostart" / "petra.desktop"


def is_running_in_flatpak():
    """Detect if application is running inside Flatpak."""
    if os.environ.get('FLATPAK_ID'):
        return True
    if Path('/.flatpak-info').exists():
        return True
    if '/app/' in str(Path(__file__).resolve()):
        return True
    return False


def is_autostart_enabled(config=None):
    """Check if autostart is enabled.

    Inside Flatpak the host autostart directory is outside the sandbox and the
    Background portal has no getter, so we track the last confirmed state in
    config['autostart'].
    """
    if is_running_in_flatpak():
        if isinstance(config, dict):
            return bool(config.get('autostart', False))
        return False
    return get_autostart_path().exists()


def _request_flatpak_background_autostart(enabled, on_complete=None):
    """Enable or disable Flatpak autostart via org.freedesktop.portal.Background."""
    try:
        from PyQt6.QtCore import QMetaType
        from PyQt6.QtDBus import QDBusArgument, QDBusConnection, QDBusMessage

        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            print("Autostart portal error: D-Bus session bus is not connected")
            if on_complete:
                on_complete(False, enabled)
            return False

        token = f"petra_bg_{uuid.uuid4().hex[:12]}"
        sender = bus.baseService().lstrip(':').replace('.', '_')
        expected_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

        class _PortalListener(QObject):
            def __init__(self, req_path):
                super().__init__()
                self._req_path = req_path
                self._done = False
                self._timeout = QTimer(self)
                self._timeout.setSingleShot(True)
                self._timeout.timeout.connect(self._on_timeout)
                self._timeout.start(30000)

            def _cleanup(self):
                if self._done:
                    return
                self._done = True
                self._timeout.stop()
                bus.disconnect(
                    "org.freedesktop.portal.Desktop",
                    self._req_path,
                    "org.freedesktop.portal.Request",
                    "Response",
                    self.on_response,
                )
                _active_portal_requests.discard(self)

            def _on_timeout(self):
                print("Autostart portal request timed out")
                self._cleanup()
                if on_complete:
                    on_complete(False, enabled)

            @pyqtSlot(QDBusMessage)
            def on_response(self, msg):
                self._cleanup()
                args = msg.arguments()
                response_code = int(args[0]) if args else 2
                results = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
                if response_code == 0:
                    actual = bool(results.get('autostart', enabled))
                    print(f"Flatpak Background portal OK: autostart={actual}")
                    if on_complete:
                        on_complete(True, actual)
                else:
                    print(f"Flatpak Background portal denied/failed (code={response_code})")
                    if on_complete:
                        on_complete(False, not enabled)

        listener = _PortalListener(expected_path)
        _active_portal_requests.add(listener)

        # Subscribe before sending the method call to avoid race conditions
        bus.connect(
            "org.freedesktop.portal.Desktop",
            expected_path,
            "org.freedesktop.portal.Request",
            "Response",
            listener.on_response,
        )

        options = {
            "handle_token": token,
            "reason": "Start Petra Clipboard automatically at login",
            "autostart": bool(enabled),
            "dbus-activatable": False,
        }
        if enabled:
            # PyQt6 serializes a plain list[str] inside a{sv} as 'av', which
            # xdg-desktop-portal rejects; pack it explicitly as D-Bus 'as'.
            cmdline = QDBusArgument()
            cmdline.beginArray(QMetaType.Type.QString.value)
            for part in ("petra", "--hidden"):
                cmdline.add(part)
            cmdline.endArray()
            options["commandline"] = cmdline

        msg = QDBusMessage.createMethodCall(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Background",
            "RequestBackground",
        )
        msg.setArguments(["", options])
        reply = bus.call(msg)

        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            print(f"Autostart portal call error: {reply.errorMessage()}")
            listener._cleanup()
            if on_complete:
                on_complete(False, not enabled)
            return False

        # Clean up any legacy sandbox-local autostart file
        legacy = get_autostart_path()
        if legacy.exists():
            try:
                legacy.unlink()
            except Exception:
                pass
        return True
    except Exception as e:
        print(f"Error calling Background portal: {e}")
        if on_complete:
            on_complete(False, not enabled)
        return False


def enable_autostart(on_complete=None):
    """Enable autostart (Background portal on Flatpak, .desktop file natively)."""
    if is_running_in_flatpak():
        return _request_flatpak_background_autostart(True, on_complete=on_complete)

    config_base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / ".config"))
    autostart_dir = config_base / "autostart"
    autostart_dir.mkdir(parents=True, exist_ok=True)
    
    # Determine execution command based on environment
    if os.environ.get("APPIMAGE"):
        # If running as AppImage
        appimage_path = os.environ.get("APPIMAGE")
        exec_path = f'"{appimage_path}"'
        icon_name = "Petra"
    elif getattr(sys, 'frozen', False):
        # If compiled executable
        exec_path = f'"{sys.executable}"'
        icon_name = "accessories-clipboard"
    else:
        # If running as Python script
        main_script = Path(__file__).parent / "main.py"
        exec_path = f'python3 "{main_script}"'
        icon_name = "accessories-clipboard"
    
    desktop_content = f"""[Desktop Entry]
Type=Application
Name=Petra Clipboard
Comment=Clipboard manager with emoji support
Exec={exec_path} --hidden
Icon={icon_name}
Terminal=false
Categories=Utility;
StartupNotify=false
X-GNOME-Autostart-enabled=true
StartupWMClass=Petra
"""
    
    desktop_file = get_autostart_path()
    with open(desktop_file, 'w') as f:
        f.write(desktop_content)
    
    # Make file executable
    os.chmod(desktop_file, 0o755)
    if on_complete:
        on_complete(True, True)
    return True


def disable_autostart(on_complete=None):
    """Disable autostart (Background portal on Flatpak, remove .desktop natively)."""
    if is_running_in_flatpak():
        return _request_flatpak_background_autostart(False, on_complete=on_complete)

    desktop_file = get_autostart_path()
    if desktop_file.exists():
        desktop_file.unlink()
    if on_complete:
        on_complete(True, False)
    return True

class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.themes_manager = ThemesManager()
        self.setWindowTitle("Configuración")
        self.setFixedSize(400, 420)  # Increased to include new option
        self.setModal(True)

        self.apply_dark_theme()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # Title removed per user request
        title = QLabel("")
        title.setObjectName("settings_title")
        layout.addWidget(title)

        # Grid Layout for aligned selects (Language, Theme, Open from, Shortcut)
        grid_layout = QGridLayout()
        grid_layout.setSpacing(10)
        grid_layout.setColumnStretch(1, 0) # Don't stretch input column excessively, use fixed width widgets

        # 1. Language
        self.lang_label = QLabel("")
        self.lang_label.setObjectName("settings_label")
        grid_layout.addWidget(self.lang_label, 0, 0)
        
        self.lang_combo = QComboBox()
        self.lang_combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.lang_combo.setFixedWidth(180)
        self.lang_combo.addItem("Español", 'es')
        self.lang_combo.addItem("English", 'en')
        grid_layout.addWidget(self.lang_combo, 0, 1)

        # 2. Theme
        self.theme_label = QLabel("Tema:")
        self.theme_label.setObjectName("settings_label")
        grid_layout.addWidget(self.theme_label, 1, 0)
        
        self.theme_combo = QComboBox()
        self.theme_combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.theme_combo.setFixedWidth(180)
        
        # Add available themes
        themes = self.themes_manager.get_theme_names()
        for theme_id, theme_name in themes:
            self.theme_combo.addItem(theme_name, theme_id)
        grid_layout.addWidget(self.theme_combo, 1, 1)

        sim = getattr(self.parent(), 'input_simulator', None) if self.parent() else None
        is_wayland = (
            (sim is not None and getattr(sim, 'display_server', None) == 'wayland')
            or bool(os.environ.get('WAYLAND_DISPLAY'))
        )

        # 3. Open Position (X11 only; Wayland compositors ignore client move() / cursor pos)
        next_row = 2
        self.open_pos_label = None
        self.open_pos_combo = None
        if not is_wayland:
            self.open_pos_label = QLabel("Abrir desde:")
            self.open_pos_label.setObjectName("settings_label")
            grid_layout.addWidget(self.open_pos_label, next_row, 0)
            
            self.open_pos_combo = QComboBox()
            self.open_pos_combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.open_pos_combo.setFixedWidth(180)
            self.open_pos_combo.addItem("Posición del mouse", 'mouse')
            self.open_pos_combo.addItem("Centro de pantalla", 'center')
            self.open_pos_combo.addItem("Izquierda de pantalla", 'left')
            self.open_pos_combo.addItem("Derecha de pantalla", 'right')
            grid_layout.addWidget(self.open_pos_combo, next_row, 1)
            next_row += 1

        # 4. Shortcut (combo hidden on Flatpak Wayland compositors without GlobalShortcuts portal)
        sm = getattr(self.parent(), 'shortcut_manager', None) if self.parent() else None
        manual_shortcut = is_running_in_flatpak() and bool(getattr(sm, 'requires_manual_setup', False))

        self.shortcut_label = QLabel("Shortcut:")
        self.shortcut_label.setObjectName("settings_label")
        grid_layout.addWidget(self.shortcut_label, next_row, 0)

        self.shortcut_combo = None
        self.shortcut_error_label = None
        if not manual_shortcut:
            self.shortcut_combo = QComboBox()
            self.shortcut_combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.shortcut_combo.setFixedWidth(180)
            
            # Common shortcuts options
            common_shortcuts = [
                "Super + v",
                "Ctrl + Alt + v",
                "Alt + v",
                "Alt + z",
                "Alt + x",
                "Alt + space"
            ]
            self.shortcut_combo.addItems(common_shortcuts)
            grid_layout.addWidget(self.shortcut_combo, next_row, 1)

            self.shortcut_error_label = QLabel("✖")
            self.shortcut_error_label.setObjectName("shortcut_error_label")
            self.shortcut_error_label.setStyleSheet("color: #ef4444; font-weight: bold;")
            self.shortcut_error_label.hide()
            grid_layout.addWidget(self.shortcut_error_label, next_row, 2)

        # Align grid to the left
        grid_container = QWidget()
        gcl = QHBoxLayout(grid_container)
        gcl.setContentsMargins(0, 0, 0, 0)
        gcl.addLayout(grid_layout)
        gcl.addStretch() # Push everything to the left
        
        layout.addWidget(grid_container)

        # Flatpak: only show manual shortcut hint on compositors that lack
        # both the GlobalShortcuts portal and X11 key grabbing.
        self.flatpak_shortcut_hint = None
        dialog_height = 390 if is_wayland else 420
        if manual_shortcut:
            self.flatpak_shortcut_hint = QLabel()
            self.flatpak_shortcut_hint.setObjectName("settings_label")
            self.flatpak_shortcut_hint.setWordWrap(True)
            self.flatpak_shortcut_hint.setTextFormat(Qt.TextFormat.RichText)
            self.flatpak_shortcut_hint.setOpenExternalLinks(False)
            self.flatpak_shortcut_hint.setTextInteractionFlags(
                Qt.TextInteractionFlag.LinksAccessibleByMouse
            )
            self.flatpak_shortcut_hint.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            self.flatpak_shortcut_hint.setStyleSheet("font-size: 11px; background: transparent;")
            self.flatpak_shortcut_hint.linkActivated.connect(self._on_open_flatpak_support)
            layout.addWidget(self.flatpak_shortcut_hint)
            dialog_height += 24
        # 5 & 6. Max History and Max Images (Grid aligned)
        limits_container = QWidget()
        limits_layout = QGridLayout(limits_container)
        limits_layout.setContentsMargins(0, 0, 0, 0)
        limits_layout.setSpacing(10)
        limits_layout.setColumnStretch(2, 1) # Push everything to the left

        # Max History Items (Top)
        self.max_clips_label = QLabel("Máx. elementos en historial:")
        self.max_clips_label.setObjectName("settings_label")
        limits_layout.addWidget(self.max_clips_label, 0, 0)

        self.max_clips_sb = QSpinBox()
        self.max_clips_sb.setRange(10, 100)
        self.max_clips_sb.setFixedWidth(50)
        limits_layout.addWidget(self.max_clips_sb, 0, 1)

        # Max Images in Cache (Bottom)
        self.max_images_label = QLabel("Máx. imágenes en caché:")
        self.max_images_label.setObjectName("settings_label")
        limits_layout.addWidget(self.max_images_label, 1, 0)
        
        self.max_images_sb = QSpinBox()
        self.max_images_sb.setRange(1, 100)
        self.max_images_sb.setFixedWidth(50)
        limits_layout.addWidget(self.max_images_sb, 1, 1)

        layout.addWidget(limits_container)

        # Show/Hide clear-all button
        self.show_clear_cb = QCheckBox("Mostrar botón 'Borrar todo' en la cabecera")
        self.show_clear_cb.setObjectName("settings_checkbox")
        layout.addWidget(self.show_clear_cb)

        # Show/Hide pin-window button
        self.show_pin_cb = QCheckBox("Mostrar botón 'Fijar ventana' en la cabecera")
        self.show_pin_cb.setObjectName("settings_checkbox")
        layout.addWidget(self.show_pin_cb)

        # Start with system (autostart)
        self.autostart_cb = QCheckBox("Iniciar con el sistema")
        self.autostart_cb.setObjectName("settings_checkbox")
        layout.addWidget(self.autostart_cb)

        # Wayland direct auto-paste via RemoteDesktop portal (only if portal is available)
        self.wayland_auto_paste_cb = None
        self.wayland_manual_paste_hint = None
        if (
            sim is not None
            and getattr(sim, 'display_server', None) == 'wayland'
            and callable(getattr(sim, 'is_wayland_portal_supported', None))
            and sim.is_wayland_portal_supported()
        ):
            dialog_height += 35
            self.wayland_auto_paste_cb = QCheckBox("Pegado directo en Wayland (permiso de teclado)")
            self.wayland_auto_paste_cb.setObjectName("settings_checkbox")
            layout.addWidget(self.wayland_auto_paste_cb)
        elif is_wayland and not bool(getattr(sim, 'auto_paste_available', False)):
            self.wayland_manual_paste_hint = QLabel()
            self.wayland_manual_paste_hint.setObjectName("settings_label")
            self.wayland_manual_paste_hint.setWordWrap(True)
            self.wayland_manual_paste_hint.setTextFormat(Qt.TextFormat.RichText)
            self.wayland_manual_paste_hint.setOpenExternalLinks(False)
            self.wayland_manual_paste_hint.setTextInteractionFlags(
                Qt.TextInteractionFlag.LinksAccessibleByMouse
            )
            self.wayland_manual_paste_hint.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            self.wayland_manual_paste_hint.setStyleSheet("font-size: 11px; background: transparent;")
            self.wayland_manual_paste_hint.linkActivated.connect(self._on_open_flatpak_support)
            layout.addWidget(self.wayland_manual_paste_hint)
            dialog_height += 58

        self.setFixedSize(400, dialog_height)

        layout.addStretch()

        # Buttons
        btn_row = QWidget()
        brl = QHBoxLayout(btn_row)
        brl.setContentsMargins(0, 0, 0, 0)
        
        # GitHub icon button (left side) — Tux penguin (code.png / code-new.png)
        self._github_canvas_size = 56
        self._github_draw_size = 42
        self._github_icon_folder = 'dark'
        self._github_base_pixmap = None
        self._github_dpr = 2.0
        self._update_anim_active = False
        self._wiggle_timer = None
        self._wiggle_elapsed_ms = 0
        self._wiggle_in_pause = False

        self.github_btn = QPushButton()
        self.github_btn.setFixedSize(self._github_canvas_size, self._github_canvas_size)
        self.github_btn.setIconSize(QSize(self._github_canvas_size, self._github_canvas_size))
        self.github_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.github_btn.setToolTip("Tienes la ultima versión disponible")
        self.github_btn.setStyleSheet("QPushButton { border: none; background: transparent; padding: 0px; }")
        self.github_btn.clicked.connect(self.open_update_dialog)
        brl.addWidget(self.github_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        
        brl.addStretch()
        
        self.save_btn = QPushButton("Guardar")
        self.save_btn.setObjectName("settings_save_button")
        self.save_btn.clicked.connect(self.save)
        
        self.close_btn = QPushButton("Cancelar")
        self.close_btn.setObjectName("settings_close_button")
        self.close_btn.clicked.connect(self.reject)
        
        self.quit_btn = QPushButton("Salir")
        self.quit_btn.setObjectName("settings_quit_button")
        self.quit_btn.clicked.connect(self.quit_app)
        
        brl.addWidget(self.save_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        brl.addWidget(self.close_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        brl.addWidget(self.quit_btn, alignment=Qt.AlignmentFlag.AlignBottom)

        layout.addWidget(btn_row)

        self.initialize_values()
        self.setup_translations()
        self.apply_translations(self.lang_combo.currentData())
        self.lang_combo.currentIndexChanged.connect(lambda i: self.apply_translations(self.lang_combo.itemData(i)))
        
        # Update GitHub icon based on current applied theme
        self.update_github_icon()
        
        # Apply theme to dialog
        self.apply_dark_theme()

    def update_github_icon(self):
        """Update GitHub icon (code.png / code-new.png) based on theme and update state."""
        theme = 'dark'
        if self.parent() is not None:
            theme = getattr(self.parent(), 'theme', 'dark') or 'dark'

        # Determine icon folder based on theme
        if 'light' in str(theme).lower():
            icon_folder = 'light'
        else:
            icon_folder = 'dark'
        self._github_icon_folder = icon_folder

        icons_dir = Path(__file__).parent.parent / "icons" / icon_folder
        if self._update_anim_active:
            icon_path = icons_dir / "code-new.png"
            if not icon_path.exists():
                icon_path = icons_dir / "code.png"
        else:
            icon_path = icons_dir / "code.png"

        self._github_dpr = max(2.0, float(self.devicePixelRatioF()))
        if icon_path.exists():
            src = QPixmap(str(icon_path))
            if not src.isNull():
                target_px = int(round(self._github_draw_size * self._github_dpr))
                self._github_base_pixmap = src.scaled(
                    target_px,
                    target_px,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._render_github_icon(0.0, 0.0)
                return

        self._github_base_pixmap = None

    def _render_github_icon(self, angle=0.0, dx=0.0):
        """Render the penguin icon centered on the button canvas with optional tilt and horizontal sway."""
        if self._github_base_pixmap is None or self._github_base_pixmap.isNull():
            return

        canvas = self._github_canvas_size
        draw_size = self._github_draw_size
        dpr = self._github_dpr
        px_size = int(round(canvas * dpr))

        pm = QPixmap(px_size, px_size)
        pm.fill(Qt.GlobalColor.transparent)
        pm.setDevicePixelRatio(dpr)

        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if angle != 0.0 or dx != 0.0:
            pivot_x = canvas / 2.0
            pivot_y = canvas * 0.65
            painter.translate(pivot_x + dx, pivot_y)
            painter.rotate(angle)
            painter.translate(-pivot_x, -pivot_y)

        offset = (canvas - draw_size) / 2.0
        painter.drawPixmap(
            QRectF(offset, offset, draw_size, draw_size),
            self._github_base_pixmap,
            QRectF(self._github_base_pixmap.rect()),
        )
        painter.end()

        self.github_btn.setIcon(QIcon(pm))

    def apply_dark_theme(self):
        """Force dark theme for settings dialog with borders on inputs."""
        self.setStyleSheet(
            """
            QComboBox, QSpinBox {
                border: 1px solid #FFFFFF;
                border-radius: 4px;
                padding: 4px;
            }
            QSpinBox {
                padding: 2px 6px;
            }
            QSpinBox::up-button, QSpinBox::down-button {
                width: 0px;
                height: 0px;
                border: none;
            }
            QPushButton {
                background-color: #1E1E1E;
                color: #FFFFFF;
                border: 1px solid #FFFFFF;
                border-radius: 4px;
                padding: 6px;
            }
            QPushButton:hover {
                background-color: #333333;
            }
            """
        )

    def initialize_values(self):
        try:
            if self.parent() is not None:
                parent = self.parent()
                self.max_images_sb.setValue(int(getattr(parent, 'max_images', 10)))
                self.max_clips_sb.setValue(int(getattr(parent, 'max_clips', 20)))
                
                lang = getattr(parent, 'language', 'en')
                idx = self.lang_combo.findData(lang)
                if idx >= 0:
                    self.lang_combo.setCurrentIndex(idx)
                    
                # New: load theme
                theme = getattr(parent, 'theme', 'dark')
                theme_idx = self.theme_combo.findData(theme)
                if theme_idx >= 0:
                    self.theme_combo.setCurrentIndex(theme_idx)
                    
                self.show_clear_cb.setChecked(bool(getattr(parent, 'show_clear_btn', True)))
                self.show_pin_cb.setChecked(bool(getattr(parent, 'show_pin_btn', False)))
                
                # Open position combo (X11 only)
                if self.open_pos_combo is not None:
                    open_pos = getattr(parent, 'open_position', 'mouse')
                    pos_idx = self.open_pos_combo.findData(open_pos)
                    if pos_idx >= 0:
                        self.open_pos_combo.setCurrentIndex(pos_idx)
                
                # Check if autostart is enabled
                self._initial_autostart = is_autostart_enabled(getattr(parent, 'config', None))
                self.autostart_cb.setChecked(self._initial_autostart)

                if getattr(self, 'wayland_auto_paste_cb', None) is not None:
                    self._initial_wayland_auto_paste = bool(getattr(parent, 'wayland_auto_paste', False))
                    self.wayland_auto_paste_cb.setChecked(self._initial_wayland_auto_paste)
                
                sc = getattr(parent, 'shortcut', 'Alt + space')
                if sc and self.shortcut_combo is not None:
                    # Normalize string to match options
                    sc_str = str(sc).strip()
                    index = self.shortcut_combo.findText(sc_str, Qt.MatchFlag.MatchFixedString)
                    if index >= 0:
                        self.shortcut_combo.setCurrentIndex(index)
                    else:
                        # If custom shortcut not in list, add it
                        self.shortcut_combo.addItem(sc_str)
                        self.shortcut_combo.setCurrentIndex(self.shortcut_combo.count() - 1)
        except Exception:
            pass

    def setup_translations(self):
        self.translations = {
            'es': {
                'title': 'Configuración',
                'max_images': 'Máx. imágenes en caché:',
                'max_clips': 'Máx. elementos en historial:',
                'save': 'Guardar',
                'close': 'Cancelar',
                'quit': 'Salir',
                'language': 'Idioma:',
                'theme': 'Tema:',
                'show_clear': "Mostrar botón 'Borrar todo' en la cabecera",
                'show_pin': "Mostrar botón 'Fijar ventana' en la cabecera",
                'open_from': "Abrir desde:",
                'pos_mouse': "Posición del mouse",
                'pos_center': "Centro de pantalla",
                'pos_left': "Izquierda de pantalla",
                'pos_right': "Derecha de pantalla",
                'autostart': "Iniciar con el sistema",
                'wayland_auto_paste': "Pegado directo en Wayland (permiso de teclado)",
                'wayland_auto_paste_tooltip': "Usa el portal RemoteDesktop para pegar automáticamente (Ctrl+V).\nEn GNOME puede mostrarse un indicador en la barra superior mientras la sesión esté activa.",
                'wayland_manual_paste_hint': "Tu sistema usa Wayland como entorno gráfico y el pegado directo no es soportado, por lo que al elegir un elemento estará listo para ser usado con el atajo Ctrl + V.",
                'shortcut': "⚠ Atajo:",
                'shortcut_tooltip': "Algunos atajos pueden entrar en conflicto con otros programas y hacer que Petra no responda correctamente",
                'shortcut_error': "Error al registrar el atajo. Es posible que otra aplicación ya lo esté usando.",
                'flatpak_shortcut_hint': "Por la configuración de tu equipo, necesitas agregar el atajo manualmente.",
                'flatpak_support_link': "Más información",
                'tooltip_update': 'Nueva versión disponible',
                'tooltip_no_update': 'Tienes la ultima versión disponible',
                'tooltip_flatpak_about': 'Versión y créditos'
            },
            'en': {
                'title': 'Settings',
                'max_images': 'Max images in cache:',
                'max_clips': 'Max history items:',
                'save': 'Save',
                'close': 'Cancel',
                'quit': 'Quit',
                'language': 'Language:',
                'theme': 'Theme:',
                'show_clear': "Show 'Clear All' button in header",
                'show_pin': "Show 'Pin window' button in header",
                'open_from': "Open from:",
                'pos_mouse': "Mouse position",
                'pos_center': "Center of screen",
                'pos_left': "Left of screen",
                'pos_right': "Right of screen",
                'autostart': "Start with system",
                'wayland_auto_paste': "Direct paste on Wayland (keyboard permission)",
                'wayland_auto_paste_tooltip': "Uses the RemoteDesktop portal for automatic pasting (Ctrl+V).\nGNOME may show a top-bar indicator while the session is active.",
                'wayland_manual_paste_hint': "Your system uses Wayland as its display server and direct pasting is not supported, so selecting an item makes it ready to use with the Ctrl + V shortcut.",
                'shortcut': "⚠ Shortcut:",
                'shortcut_tooltip': "Some shortcuts may conflict with other programs and cause Petra to become unresponsive",
                'shortcut_error': "Error registering shortcut. Another application might be using it.",
                'flatpak_shortcut_hint': "Due to your system's configuration, you need to add the shortcut manually.",
                'flatpak_support_link': "More info",
                'tooltip_update': 'New version available',
                'tooltip_no_update': 'You have the latest version',
                'tooltip_flatpak_about': 'Version & credits'
            }
        }

    def _render_flatpak_shortcut_hint(self, lang=None):
        """Render the Flatpak manual shortcut hint with a link to the website Support modal."""
        if getattr(self, 'flatpak_shortcut_hint', None) is None:
            return
        from html import escape
        if not lang:
            lang = self.lang_combo.currentData() or 'es'
        t = self.translations.get(lang, self.translations['es'])
        theme_id = None
        if self.parent() is not None:
            theme_id = getattr(self.parent(), 'theme', None)
        colors = self.themes_manager.get_theme_colors(theme_id)
        link_color = colors.get('link_color') or colors.get('primary', '#64BAFF')
        label_text = escape(t.get('flatpak_shortcut_hint', ''))
        link_text = escape(t.get('flatpak_support_link', 'More info'))
        support_lang = 'es' if lang == 'es' else 'en'
        support_url = f"https://gessendarien.github.io/petra-clipboard/?lang={support_lang}#support-shortcut"
        self.flatpak_shortcut_hint.setText(
            f"{label_text} "
            f"<a href=\"{support_url}\" style=\"color: {link_color}; text-decoration: underline;\">{link_text}</a>"
        )

    def _render_wayland_manual_paste_hint(self, lang=None):
        """Render the Wayland manual paste notice with a link to the website Support modal."""
        if getattr(self, 'wayland_manual_paste_hint', None) is None:
            return
        from html import escape
        if not lang:
            lang = self.lang_combo.currentData() or 'es'
        t = self.translations.get(lang, self.translations['es'])
        theme_id = None
        if self.parent() is not None:
            theme_id = getattr(self.parent(), 'theme', None)
        colors = self.themes_manager.get_theme_colors(theme_id)
        link_color = colors.get('link_color') or colors.get('primary', '#64BAFF')
        label_text = escape(t.get('wayland_manual_paste_hint', ''))
        link_text = escape(t.get('flatpak_support_link', 'More info'))
        support_lang = 'es' if lang == 'es' else 'en'
        support_url = f"https://gessendarien.github.io/petra-clipboard/?lang={support_lang}#support-paste"
        self.wayland_manual_paste_hint.setText(
            f"{label_text}<br>"
            f"<a href=\"{support_url}\" style=\"color: {link_color}; text-decoration: underline;\">{link_text}</a>"
        )

    def _on_open_flatpak_support(self, url_str):
        """Open the official Support modal in the user's default browser."""
        if url_str:
            QDesktopServices.openUrl(QUrl(url_str))

    def apply_theme(self):
        """Aplicar el tema actual al diálogo"""
        try:
            if self.parent() is not None:
                parent_theme = getattr(self.parent(), 'theme', 'dark')
                self.themes_manager.apply_theme_to_widget(self, parent_theme)
                self._render_flatpak_shortcut_hint()
                self._render_wayland_manual_paste_hint()
        except Exception:
            pass

    def save(self):
        try:
            parent = self.parent()
            if parent is not None:
                parent.max_images = int(self.max_images_sb.value())
                parent.max_clips = int(self.max_clips_sb.value())
                parent.language = self.lang_combo.currentData()
                
                # New: save theme
                parent.theme = self.theme_combo.currentData()
                
                parent.show_clear_btn = bool(self.show_clear_cb.isChecked())
                if hasattr(parent, 'clear_btn'):
                    if parent.show_clear_btn:
                        parent.clear_btn.show()
                    else:
                        parent.clear_btn.hide()
                        
                parent.show_pin_btn = bool(self.show_pin_cb.isChecked())
                if hasattr(parent, 'pin_window_btn'):
                    if parent.show_pin_btn:
                        parent.pin_window_btn.show()
                    else:
                        parent.pin_window_btn.hide()
                
                if self.open_pos_combo is not None:
                    parent.open_position = self.open_pos_combo.currentData()
                
                # Handle autostart
                desired_autostart = bool(self.autostart_cb.isChecked())
                if is_running_in_flatpak():
                    if desired_autostart != getattr(self, '_initial_autostart', False):
                        def _on_autostart_result(ok, actual_state):
                            if ok:
                                parent.config['autostart'] = bool(actual_state)
                                parent.save_config()
                        if desired_autostart:
                            enable_autostart(on_complete=_on_autostart_result)
                        else:
                            disable_autostart(on_complete=_on_autostart_result)
                else:
                    if desired_autostart:
                        enable_autostart()
                    else:
                        disable_autostart()
                        
                if self.shortcut_combo is not None:
                    parent.shortcut = self.shortcut_combo.currentText()

                # Handle Wayland RemoteDesktop auto-paste toggle
                if getattr(self, 'wayland_auto_paste_cb', None) is not None:
                    desired_wayland_paste = bool(self.wayland_auto_paste_cb.isChecked())
                    parent.wayland_auto_paste = desired_wayland_paste
                    if desired_wayland_paste:
                        if hasattr(parent, '_start_wayland_auto_paste'):
                            parent._start_wayland_auto_paste()
                    else:
                        if hasattr(parent, '_stop_wayland_auto_paste'):
                            parent._stop_wayland_auto_paste()

                
                parent.config['language'] = parent.language
                parent.config['max_images'] = parent.max_images
                parent.config['max_clips'] = parent.max_clips
                parent.config['shortcut'] = getattr(parent, 'shortcut', 'Super + v')
                parent.config['theme'] = parent.theme  # New
                
                parent.save_config()
                
                # Apply new theme
                if hasattr(parent, 'apply_theme'):
                    parent.apply_theme()
                
                # Update global shortcut when automatic registration is active
                if self.shortcut_combo is not None and hasattr(parent, 'shortcut_manager'):
                    success = parent.shortcut_manager.register_global_hotkey(parent.shortcut)
                    if not success:
                        if self.shortcut_error_label is not None:
                            self.shortcut_error_label.show()
                        return
                    elif self.shortcut_error_label is not None:
                        self.shortcut_error_label.hide()
        except Exception as e:
            print(f"DEBUG: Error saving settings: {e}")
        self.accept()

    def apply_translations(self, code):
        t = self.translations.get(code, self.translations.get('es'))
        try:
            self.setWindowTitle(t.get('title', 'Configuración'))
            
            if hasattr(self, 'max_images_label'):
                self.max_images_label.setText(t.get('max_images', self.max_images_label.text()))
                
            if hasattr(self, 'max_clips_label'):
                self.max_clips_label.setText(t.get('max_clips', self.max_clips_label.text()))
                
            if hasattr(self, 'show_clear_cb'):
                self.show_clear_cb.setText(t.get('show_clear', self.show_clear_cb.text()))
                
            if getattr(self, 'shortcut_label', None) is not None:
                self.shortcut_label.setText(t.get('shortcut', self.shortcut_label.text()))
                self.shortcut_label.setToolTip(t.get('shortcut_tooltip', ''))
                
            if getattr(self, 'shortcut_error_label', None) is not None:
                self.shortcut_error_label.setToolTip(t.get('shortcut_error', ''))

            if getattr(self, 'flatpak_shortcut_hint', None) is not None:
                self._render_flatpak_shortcut_hint(code)
                
            if hasattr(self, 'lang_label'):
                self.lang_label.setText(t.get('language', self.lang_label.text()))
                
            if hasattr(self, 'github_btn'):
                if getattr(self, '_update_anim_active', False):
                    self.github_btn.setToolTip(t.get('tooltip_update', 'Nueva versión disponible'))
                elif is_running_in_flatpak():
                    self.github_btn.setToolTip(t.get('tooltip_flatpak_about', 'Versión y créditos'))
                else:
                    self.github_btn.setToolTip(t.get('tooltip_no_update', 'Tienes la ultima versión disponible'))
                
            # New: translate theme label
            if hasattr(self, 'theme_label'):
                self.theme_label.setText(t.get('theme', self.theme_label.text()))
                
            if hasattr(self, 'show_pin_cb'):
                self.show_pin_cb.setText(t.get('show_pin', self.show_pin_cb.text()))
            
            if getattr(self, 'open_pos_label', None) is not None:
                self.open_pos_label.setText(t.get('open_from', self.open_pos_label.text()))
            
            if getattr(self, 'open_pos_combo', None) is not None:
                # Update combo items with translations
                self.open_pos_combo.setItemText(0, t.get('pos_mouse', 'Posición del mouse'))
                self.open_pos_combo.setItemText(1, t.get('pos_center', 'Centro de pantalla'))
                self.open_pos_combo.setItemText(2, t.get('pos_left', 'Izquierda de pantalla'))
                self.open_pos_combo.setItemText(3, t.get('pos_right', 'Derecha de pantalla'))
            
            if hasattr(self, 'autostart_cb'):
                self.autostart_cb.setText(t.get('autostart', self.autostart_cb.text()))
            if getattr(self, 'wayland_auto_paste_cb', None) is not None:
                self.wayland_auto_paste_cb.setText(
                    t.get('wayland_auto_paste', self.wayland_auto_paste_cb.text())
                )
                self.wayland_auto_paste_cb.setToolTip(
                    t.get('wayland_auto_paste_tooltip', '')
                )
            if getattr(self, 'wayland_manual_paste_hint', None) is not None:
                self._render_wayland_manual_paste_hint(code)
                
            if hasattr(self, 'save_btn'):
                self.save_btn.setText(t.get('save', self.save_btn.text()))
            if hasattr(self, 'close_btn'):
                self.close_btn.setText(t.get('close', self.close_btn.text()))
            if hasattr(self, 'quit_btn'):
                self.quit_btn.setText(t.get('quit', self.quit_btn.text()))
        except Exception:
            pass
    
    def quit_app(self):
        """Quit the application completely"""
        from PyQt6.QtWidgets import QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
        from PyQt6.QtCore import Qt
        
        # Confirmation dialog
        lang = self.lang_combo.currentData() if hasattr(self, 'lang_combo') else 'en'
        if lang == 'es':
            title = "Confirmar"
            text = "¿Estás seguro de que quieres cerrar Petra?"
            yes_text = "Sí"
            no_text = "No"
        else:
            title = "Confirm"
            text = "Are you sure you want to quit Petra?"
            yes_text = "Yes"
            no_text = "No"
        
        # Get themes_manager from parent (main window) which has current theme
        parent_win = self.parent()
        if parent_win and hasattr(parent_win, 'themes_manager'):
            theme = parent_win.themes_manager.get_current_theme()
        else:
            theme = self.themes_manager.get_current_theme() if hasattr(self, 'themes_manager') else {"colors": {}}
        colors = theme.get("colors", {})
        text_color = colors.get("confirm_text", "#FFFFFF")

        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setFixedSize(320, 130)
        
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 20, 20, 20)
        
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color: {text_color}; font-size: 14px; background: transparent;")
        lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        lbl.setWordWrap(True)
        layout.addWidget(lbl)
        
        layout.addSpacing(10)
        
        btn_layout = QHBoxLayout()
        btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn_layout.setSpacing(20)
        
        btn_style = """
            QPushButton {
                background-color: #1E1E1E;
                color: #FFFFFF;
                border: 1px solid #FFFFFF;
                border-radius: 4px;
                padding: 6px 16px;
                min-width: 60px;
            }
            QPushButton:hover {
                background-color: #333333;
            }
        """
        
        btn_no = QPushButton(no_text)
        btn_no.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_no.setStyleSheet(btn_style)
        
        btn_yes = QPushButton(yes_text)
        btn_yes.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_yes.setStyleSheet(btn_style)
        
        btn_no.clicked.connect(dlg.reject)
        btn_yes.clicked.connect(dlg.accept)
        
        btn_layout.addWidget(btn_no)
        btn_layout.addWidget(btn_yes)
        
        layout.addLayout(btn_layout)

        try:
            accepted = (dlg.exec() == QDialog.DialogCode.Accepted)
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

        if accepted:
            self.reject()
            if self.parent() and hasattr(self.parent(), 'quit_application'):
                self.parent().quit_application()
            else:
                QApplication.quit()
    
    def open_github(self):
        """Open the project website in the default browser"""
        QDesktopServices.openUrl(QUrl("https://gessendarien.github.io/petra-clipboard/"))

    # ── Update animation ──────────────────────────────────────────────

    _WIGGLE_INTERVAL_MS = 20
    _WIGGLE_DURATION_MS = 900
    _WIGGLE_PAUSE_MS = 1300
    _WIGGLE_CYCLES = 3.0
    _WIGGLE_MAX_ANGLE = 13.0
    _WIGGLE_MAX_DX = 2.5

    def start_update_animation(self):
        """Switch to code-new.png and play a side-to-side wiggle + pause animation."""
        self._update_anim_active = True

        # Set tooltip based on language
        lang = self.lang_combo.currentData() if hasattr(self, 'lang_combo') else None
        if not lang:
            parent_win = self.parent()
            lang = getattr(parent_win, 'language', 'es') if parent_win else 'es'
        tip = "Nueva versión disponible" if lang == 'es' else "New version available"
        self.github_btn.setToolTip(tip)

        # Load code-new.png for the active theme
        self.update_github_icon()

        # Start wiggle timer (side-to-side shake, pause, repeat)
        self._wiggle_elapsed_ms = 0
        self._wiggle_in_pause = False
        if self._wiggle_timer is None:
            self._wiggle_timer = QTimer(self)
            self._wiggle_timer.setInterval(self._WIGGLE_INTERVAL_MS)
            self._wiggle_timer.timeout.connect(self._tick_wiggle_animation)
        self._wiggle_timer.start()

    def _tick_wiggle_animation(self):
        """Advance the side-to-side wiggle + pause cycle."""
        cycle_ms = self._WIGGLE_DURATION_MS + self._WIGGLE_PAUSE_MS
        self._wiggle_elapsed_ms = (self._wiggle_elapsed_ms + self._WIGGLE_INTERVAL_MS) % cycle_ms

        if self._wiggle_elapsed_ms < self._WIGGLE_DURATION_MS:
            self._wiggle_in_pause = False
            progress = self._wiggle_elapsed_ms / float(self._WIGGLE_DURATION_MS)
            envelope = math.sin(math.pi * progress) ** 0.75
            wave = math.sin(2.0 * math.pi * self._WIGGLE_CYCLES * progress)
            angle = self._WIGGLE_MAX_ANGLE * wave * envelope
            dx = self._WIGGLE_MAX_DX * wave * envelope
            self._render_github_icon(angle, dx)
        elif not self._wiggle_in_pause:
            self._wiggle_in_pause = True
            self._render_github_icon(0.0, 0.0)

    def stop_update_animation(self):
        """Stop wiggle animation and restore the static code.png icon."""
        self._update_anim_active = False
        if self._wiggle_timer is not None:
            self._wiggle_timer.stop()
        self.update_github_icon()
        lang = self.lang_combo.currentData() if hasattr(self, 'lang_combo') else 'es'
        t = self.translations.get(lang, self.translations.get('es', {}))
        self.github_btn.setToolTip(t.get('tooltip_no_update', 'Tienes la ultima versión disponible'))

    def done(self, result):
        if self._wiggle_timer is not None:
            self._wiggle_timer.stop()
        super().done(result)

    # ── Update dialog launcher ────────────────────────────────────────

    def open_update_dialog(self):
        """Open the UpdateDialog from the settings window."""
        from updater import detect_install_type, _read_version
        parent_win = self.parent()
        version = getattr(parent_win, '_update_available_version', None) if parent_win else None
        install_type = detect_install_type()
        lang = self.lang_combo.currentData() if hasattr(self, 'lang_combo') else 'es'
        # Get primary color from theme
        primary_color = '#A855F7'
        theme_id = None
        if parent_win and hasattr(parent_win, 'themes_manager'):
            try:
                theme_id = getattr(parent_win, 'theme', 'dark')
                colors = parent_win.themes_manager.get_theme_colors(theme_id)
                primary_color = colors.get('primary', primary_color)
            except Exception:
                pass
        current_version = _read_version()
        # Check if this version was ignored
        ignored = None
        if parent_win and hasattr(parent_win, 'config'):
            ignored = parent_win.config.get('ignored_update')
        dlg = UpdateDialog(self, version, install_type, lang,
                           primary_color, current_version, theme_id, ignored)
        try:
            dlg.exec()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()


class UpdateDialog(QDialog):
    """Dialog shown when user clicks the code/github button in settings."""

    TRANSLATIONS = {
        'es': {
            'window_title': 'Actualización',
            'about_title': 'Acerca de Petra',
            'version_label': 'Versión {version}',
            'update_available': 'Nueva versión disponible {version}',
            'flatpak_update_available': 'Nueva versión disponible',
            'flatpak_update_body': 'Realiza la actualización desde tu gestor de software.',
            'up_to_date': 'Tienes la última versión {version}',
            'snap_available': 'Nueva versión {version} disponible en la tienda de aplicaciones',
            'snap_up_to_date': 'Tienes la última versión {version}',
            'no_remind': 'No volver a recordar',
            'credits': 'Créditos',
            'update': 'Actualizar',
            'update_title': 'Actualización',
            'error_title': 'Error',
            'ok': 'Aceptar',
        },
        'en': {
            'window_title': 'Update',
            'about_title': 'About Petra',
            'version_label': 'Version {version}',
            'update_available': 'New version available {version}',
            'flatpak_update_available': 'New version available',
            'flatpak_update_body': 'Install the update from your software manager.',
            'up_to_date': 'You have the latest version {version}',
            'snap_available': 'New version {version} available in the app store',
            'snap_up_to_date': 'You have the latest version {version}',
            'no_remind': 'Don\'t remind me again',
            'credits': 'Credits',
            'update': 'Update',
            'update_title': 'Update',
            'error_title': 'Error',
            'ok': 'OK',
        },
    }

    def __init__(self, parent=None, version=None, install_type='deb', lang='es',
                 primary_color='#A855F7', current_version='0.0.1',
                 theme_id=None, ignored_version=None):
        super().__init__(parent)
        self.version = version
        self.install_type = install_type
        self.lang = lang
        self._theme_id = theme_id
        self._downloader = None
        self.t = self.TRANSLATIONS.get(lang, self.TRANSLATIONS['es'])
        self._primary_color = primary_color

        # Track if this update was previously ignored
        self._is_ignored = (ignored_version == version) if version else False

        self.setFixedWidth(380)
        self.setModal(True)
        self.setWindowTitle(
            self.t['window_title'] if (version or install_type != 'flatpak') else self.t['about_title']
        )
        self.setObjectName("SettingsDialog")
        self._apply_theme_style(parent, theme_id)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        # ── Title label ──
        if install_type == 'flatpak':
            if version:
                if version == 'flatpak-update':
                    title_text = self.t['flatpak_update_available']
                else:
                    title_text = self.t['update_available'].format(version=version)
            else:
                title_text = self.t['version_label'].format(version=current_version)
            title = QLabel(title_text)
        elif version:
            title = QLabel(self.t['update_available'].format(version=version))
        else:
            title = QLabel(self.t['up_to_date'].format(version=current_version))
        tm = ThemesManager()
        is_light_theme = (tm.get_icons_folder(theme_id) == 'light') if theme_id else False
        text_color = '#000000' if is_light_theme else '#FFFFFF'
        self._text_color = text_color

        title.setObjectName("settings_label")
        title.setStyleSheet(f"font-weight: bold; color: {text_color}; background: transparent;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setWordWrap(True)
        layout.addWidget(title)

        store_managed = install_type in ('snap', 'flatpak')

        # ── Body (depends on install_type) ──
        if install_type == 'flatpak' and version:
            body = QLabel(self.t['flatpak_update_body'])
            body.setObjectName("settings_label")
            body.setStyleSheet(f"color: {text_color}; background: transparent;")
            body.setAlignment(Qt.AlignmentFlag.AlignCenter)
            body.setWordWrap(True)
            layout.addWidget(body)
        elif install_type == 'snap':
            if version:
                body = QLabel(self.t['snap_available'].format(version=version))
            else:
                body = QLabel(self.t['snap_up_to_date'].format(version=current_version))
            body.setObjectName("settings_label")
            body.setStyleSheet(f"color: {text_color}; background: transparent;")
            body.setAlignment(Qt.AlignmentFlag.AlignCenter)
            body.setWordWrap(True)
            layout.addWidget(body)

        if version and not store_managed:
            self.ignore_cb = QCheckBox(self.t['no_remind'])
            self.ignore_cb.setObjectName("settings_checkbox")
            if self._is_ignored:
                self.ignore_cb.setChecked(True)
            # Save immediately on toggle
            self.ignore_cb.toggled.connect(self._on_ignore_toggled)
            layout.addWidget(self.ignore_cb)

        layout.addStretch()

        # Buttons row
        btn_row = QHBoxLayout()
        credits_btn = QPushButton(self.t['credits'])
        credits_btn.setObjectName("settings_close_button")
        credits_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        credits_btn.clicked.connect(self._open_credits)
        
        if store_managed:
            btn_row.addStretch()
            btn_row.addWidget(credits_btn)
            btn_row.addStretch()
            layout.addLayout(btn_row)
        else:
            btn_row.addWidget(credits_btn)
            btn_row.addSpacing(12)

            self._update_stack = QStackedWidget()
            self._update_stack.setObjectName("update_stack")
            self._update_stack.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )

            update_page = QWidget()
            update_page.setObjectName("update_page")
            update_page_layout = QHBoxLayout(update_page)
            update_page_layout.setContentsMargins(0, 0, 0, 0)
            update_page_layout.addStretch()

            self.update_btn = QPushButton(self.t['update'])
            self.update_btn.setObjectName("settings_save_button")
            self.update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.update_btn.clicked.connect(self._start_update)
            if not version:
                self.update_btn.setEnabled(False)
            update_page_layout.addWidget(self.update_btn)

            progress_page = QWidget()
            progress_page.setObjectName("progress_page")
            progress_page_layout = QHBoxLayout(progress_page)
            progress_page_layout.setContentsMargins(0, 0, 0, 0)

            self.progress_bar = QProgressBar()
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setFixedHeight(self.update_btn.sizeHint().height())
            progress_page_layout.addWidget(self.progress_bar)

            self._update_stack.addWidget(update_page)
            self._update_stack.addWidget(progress_page)
            self._update_stack.setCurrentIndex(0)
            btn_row.addWidget(self._update_stack, 1)

            layout.addLayout(btn_row)

        self.adjustSize()

    def _build_dialog_stylesheet(self, parent, theme_id):
        """Build a clean dialog stylesheet without painting QWidget dark/gray boxes behind labels or checkboxes."""
        tm = getattr(parent, 'themes_manager', None) if parent else None
        if tm is None:
            tm = ThemesManager()
        is_light_theme = (tm.get_icons_folder(theme_id) == 'light') if theme_id else False
        bg_color = "#FFFFFF" if is_light_theme else "#1A1A1A"
        text_color = "#000000" if is_light_theme else "#FFFFFF"
        if theme_id:
            try:
                colors = tm.get_theme_colors(theme_id)
                bg_color = colors.get('settings_window', bg_color)
            except Exception:
                pass
        return f"""
            QDialog#SettingsDialog {{
                background-color: {bg_color};
                border-radius: 12px;
            }}
            QWidget#update_stack, QWidget#update_page, QWidget#progress_page {{
                background-color: transparent;
            }}
            QLabel#settings_label {{
                color: {text_color};
                background-color: transparent;
                font-size: 14px;
            }}
            QCheckBox#settings_checkbox {{
                color: {text_color};
                font-size: 14px;
                spacing: 8px;
            }}
            QDialog#SettingsDialog QPushButton#settings_save_button {{
                background-color: #1E1E1E;
                color: #FFFFFF;
                border: 1px solid #FFFFFF;
                padding: 8px 16px;
                border-radius: 4px;
                font-size: 14px;
                font-weight: bold;
                min-width: 80px;
            }}
            QDialog#SettingsDialog QPushButton#settings_save_button:hover {{
                background-color: #333333;
            }}
            QDialog#SettingsDialog QPushButton#settings_save_button:pressed {{
                background-color: #333333;
                padding-top: 9px;
                padding-bottom: 7px;
            }}
            QDialog#SettingsDialog QPushButton#settings_save_button:disabled {{
                background-color: #1E1E1E;
                color: #888888;
                border: 1px solid #888888;
            }}
            QDialog#SettingsDialog QPushButton#settings_close_button {{
                background-color: #1E1E1E;
                color: #FFFFFF;
                border: 1px solid #FFFFFF;
                padding: 8px 16px;
                border-radius: 4px;
                font-size: 14px;
                min-width: 80px;
            }}
            QDialog#SettingsDialog QPushButton#settings_close_button:hover {{
                background-color: #333333;
            }}
            QDialog#SettingsDialog QPushButton#settings_close_button:pressed {{
                background-color: #333333;
                padding-top: 9px;
                padding-bottom: 7px;
            }}
            QProgressBar {{
                border: 1px solid #555;
                border-radius: 4px;
                text-align: center;
                color: {text_color};
                background: rgba(128, 128, 128, 30);
            }}
            QProgressBar::chunk {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #337950, stop:1 #266241);
                border-radius: 3px;
            }}
        """

    def _apply_theme_style(self, parent, theme_id):
        """Apply scoped dialog styling matching the active theme."""
        self.setStyleSheet(self._build_dialog_stylesheet(parent, theme_id))

    def _on_ignore_toggled(self, checked):
        """Save/clear ignored_update immediately when checkbox is toggled."""
        parent_win = self.parent()
        if parent_win and not hasattr(parent_win, 'config'):
            parent_win = parent_win.parent()
        if parent_win and hasattr(parent_win, 'config') and hasattr(parent_win, 'save_config'):
            if checked and self.version:
                parent_win.config['ignored_update'] = self.version
            else:
                parent_win.config.pop('ignored_update', None)
            parent_win.save_config()

    def _open_credits(self):
        QDesktopServices.openUrl(QUrl("https://gessendarien.github.io/petra-clipboard/"))

    def _start_update(self):
        """Begin downloading and installing the update."""
        from updater import UpdateDownloader

        parent_win = self.parent()
        if parent_win:
            parent_win.setEnabled(False)

        if hasattr(self, '_update_stack'):
            self._update_stack.setCurrentIndex(1)
        else:
            if hasattr(self, 'update_btn'):
                self.update_btn.setVisible(False)
            self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)

        self._downloader = UpdateDownloader(
            self.version, self.install_type, self, lang=self.lang
        )
        self._downloader.progress.connect(self.progress_bar.setValue)
        self._downloader.finished.connect(self._on_update_finished)
        self._downloader.start()

    def _show_error_dialog(self, message):
        """Show a themed error dialog without default Qt label context menus or dark text strips."""
        dlg = QDialog(self)
        dlg.setWindowTitle(self.t['error_title'])
        dlg.setModal(True)
        dlg.setFixedWidth(360)
        dlg.setObjectName("SettingsDialog")
        dlg.setStyleSheet(self._build_dialog_stylesheet(self.parent(), self._theme_id))

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)

        lbl = QLabel(message)
        lbl.setObjectName("settings_label")
        lbl.setStyleSheet(f"color: {self._text_color}; background: transparent; font-size: 13px;")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        lbl.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        layout.addWidget(lbl)

        btn_row = QHBoxLayout()
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ok_btn = QPushButton(self.t['ok'])
        ok_btn.setObjectName("settings_close_button")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(ok_btn)
        layout.addLayout(btn_row)

        dlg.adjustSize()
        try:
            dlg.exec()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()

    def _on_update_finished(self, success, message):
        parent_win = self.parent()
        if success:
            # Clear ignored_update since we just updated
            main_win = parent_win
            if main_win and not hasattr(main_win, 'config'):
                main_win = main_win.parent()
            if main_win and hasattr(main_win, 'config') and hasattr(main_win, 'save_config'):
                main_win.config.pop('ignored_update', None)
                main_win.save_config()
            self._restart_application()
        else:
            if message == "cancelled":
                if parent_win:
                    parent_win.setEnabled(True)
                if hasattr(self, '_update_stack'):
                    self._update_stack.setCurrentIndex(0)
                else:
                    self.progress_bar.setVisible(False)
                    if hasattr(self, 'update_btn'):
                        self.update_btn.setVisible(True)
            else:
                self._show_error_dialog(message)
                if parent_win:
                    parent_win.setEnabled(True)
                if hasattr(self, '_update_stack'):
                    self._update_stack.setCurrentIndex(0)
                else:
                    self.progress_bar.setVisible(False)
                    if hasattr(self, 'update_btn'):
                        self.update_btn.setVisible(True)

    def _restart_application(self):
        """Restart the application after a successful update."""
        import sys
        import os
        try:
            # If running inside an AppImage, os.environ["APPIMAGE"] holds the path to the AppImage itself.
            appimage_path = os.environ.get("APPIMAGE")
            if appimage_path:
                os.execv(appimage_path, [appimage_path] + sys.argv[1:])
            else:
                os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception as e:
            print(f"Failed to restart: {e}")
            from PyQt6.QtWidgets import QApplication
            QApplication.quit()

    def closeEvent(self, event):
        super().closeEvent(event)


class ImagePreviewDialog(QDialog):
    """Lightweight dialog for image previews.
    
    Features:
    - Max size: 400x400px
    - Closes with: Escape, click outside, click on image
    - Frameless for clean appearance
    - Lightweight on resources
    - Colors adapted to current theme
    """
    
    MAX_SIZE = 400
    
    def __init__(self, image, parent=None, qr_text=None, qr_is_url=False):
        """
        Args:
            image: QImage or QPixmap of the image to display
            parent: Parent widget (optional)
            qr_text: Decoded QR content if image contains a QR code (optional)
            qr_is_url: Whether qr_text is a URL (suppresses bottom-right QR copy button)
        """
        super().__init__(parent)
        
        from PyQt6.QtGui import QPixmap
        
        # Get current theme colors from parent
        bg_color = '#1A1A1A'  # fallback (header color)
        try:
            if parent and hasattr(parent, 'themes_manager'):
                colors = parent.themes_manager.get_theme_colors()
                bg_color = colors.get('header', bg_color)
        except Exception:
            pass
        
        # Configure frameless window
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | 
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Popup  # Popup closes on focus loss
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        
        # Convert QImage to QPixmap if necessary
        if hasattr(image, 'toImage'):  # Is QPixmap
            self.pixmap = image
        else:  # Is QImage
            self.pixmap = QPixmap.fromImage(image)
        
        # Scale image maintaining aspect ratio
        scaled = self.pixmap.scaled(
            self.MAX_SIZE, self.MAX_SIZE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        
        # Main layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        
        # Container with background and rounded border (using theme colors)
        container = QWidget()
        container.setObjectName("image_preview_container")
        container.setStyleSheet(f"""
            QWidget#image_preview_container {{
                background-color: {bg_color};
                border: none;
                border-radius: 12px;
            }}
        """)
        
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(8, 8, 8, 8)
        
        # Label to display image
        self.image_label = QLabel()
        self.image_label.setPixmap(scaled)
        self.image_label.setFixedSize(scaled.size())
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.image_label.setStyleSheet("background-color: transparent;")
        
        # Floating overlay corner buttons (no extra margin)
        from PyQt6.QtWidgets import QGraphicsOpacityEffect

        class _OverlayCornerButton(QPushButton):
            def __init__(self, btn_parent, icon_pixmap=None, draw_size=16):
                super().__init__(btn_parent)
                self._icon_pixmap = icon_pixmap
                self._draw_size = draw_size
                self._opacity_fx = QGraphicsOpacityEffect(self)
                self._opacity_fx.setOpacity(0.45)
                self.setGraphicsEffect(self._opacity_fx)

            def enterEvent(self, event):
                self._opacity_fx.setOpacity(1.0)
                super().enterEvent(event)

            def leaveEvent(self, event):
                self._opacity_fx.setOpacity(0.45)
                super().leaveEvent(event)

            def paintEvent(self, event):
                super().paintEvent(event)
                if self._icon_pixmap is not None and not self._icon_pixmap.isNull():
                    painter = QPainter(self)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    x = (self.width() - self._draw_size) / 2.0
                    y = (self.height() - self._draw_size) / 2.0
                    painter.drawPixmap(
                        QRectF(x, y, self._draw_size, self._draw_size),
                        self._icon_pixmap,
                        QRectF(self._icon_pixmap.rect()),
                    )
                    painter.end()

        icons_folder = 'dark'
        try:
            if parent and hasattr(parent, 'themes_manager'):
                icons_folder = parent.themes_manager.get_icons_folder()
        except Exception:
            pass

        def _load_corner_pixmap(filename):
            p = Path(__file__).parent.parent / 'icons' / icons_folder / filename
            if p.exists():
                pm = QPixmap(str(p))
                if not pm.isNull():
                    return pm.scaled(
                        32, 32,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
            return None

        btn_size = 24
        self.save_requested = False
        self.copy_qr_requested = False

        save_pixmap = _load_corner_pixmap('save.png')
        self.save_btn = _OverlayCornerButton(self.image_label, icon_pixmap=save_pixmap, draw_size=16)
        self.save_btn.setObjectName("image_preview_save_btn")
        self.save_btn.setFixedSize(btn_size, btn_size)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if save_pixmap is None:
            self.save_btn.setText("💾")

        self.save_btn.setStyleSheet(f"""
            QPushButton#image_preview_save_btn {{
                background-color: {bg_color};
                border: none;
                border-top-left-radius: 0px;
                border-top-right-radius: 0px;
                border-bottom-right-radius: 0px;
                border-bottom-left-radius: 6px;
                font-size: 14px;
                padding: 0px;
            }}
        """)
        self.save_btn.move(max(0, scaled.width() - btn_size), 0)
        self.save_btn.raise_()
        self.save_btn.clicked.connect(self._on_save_clicked)

        # Top-left QR copy button: shown for any image containing a QR code
        if qr_text:
            qr_pixmap = _load_corner_pixmap('qr.png')
            self.copy_qr_btn = _OverlayCornerButton(self.image_label, icon_pixmap=qr_pixmap, draw_size=16)
            self.copy_qr_btn.setObjectName("image_preview_qr_btn")
            self.copy_qr_btn.setFixedSize(btn_size, btn_size)
            self.copy_qr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.copy_qr_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.copy_qr_btn.setStyleSheet(f"""
                QPushButton#image_preview_qr_btn {{
                    background-color: {bg_color};
                    border: none;
                    border-top-left-radius: 0px;
                    border-top-right-radius: 0px;
                    border-bottom-right-radius: 6px;
                    border-bottom-left-radius: 0px;
                    padding: 0px;
                }}
            """)
            self.copy_qr_btn.move(0, 0)
            self.copy_qr_btn.raise_()
            self.copy_qr_btn.clicked.connect(self._on_copy_qr_clicked)

        container_layout.addWidget(self.image_label)
        layout.addWidget(container)
        
        # Adjust size to content
        self.adjustSize()
        
        # Center on screen or near cursor
        self._center_on_cursor()

    def _on_save_clicked(self):
        """Mark save requested and close preview so the file dialog opens cleanly."""
        self.save_requested = True
        self.close()

    def _on_copy_qr_clicked(self):
        """Mark QR text copy requested and close preview."""
        self.copy_qr_requested = True
        self.close()
    
    def _center_on_cursor(self):
        """Position dialog near mouse cursor."""
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtGui import QCursor
        
        cursor_pos = QCursor.pos()
        screen = QApplication.primaryScreen().geometry()
        
        # Calculate position centered on cursor
        x = cursor_pos.x() - self.width() // 2
        y = cursor_pos.y() - self.height() // 2
        
        # Ensure it doesn't go off screen edges
        if x < 10:
            x = 10
        elif x + self.width() > screen.width() - 10:
            x = screen.width() - self.width() - 10
            
        if y < 10:
            y = 10
        elif y + self.height() > screen.height() - 10:
            y = screen.height() - self.height() - 10
        
        self.move(x, y)
    
    def mousePressEvent(self, event):
        """Close dialog when clicking anywhere."""
        self.close()
        super().mousePressEvent(event)
    
    def keyPressEvent(self, event):
        """Close with Escape."""
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class TextPreviewDialog(QDialog):
    """Lightweight frameless dialog for previewing long text clips.

    Features:
    - Adapts size to text length up to MAX_WIDTH x MAX_HEIGHT
    - Nested vertical scroll when text exceeds max height
    - Closes with Escape or clicking outside (Qt.WindowType.Popup)
    - Colors adapted to current theme
    """

    MIN_WIDTH = 280
    MAX_WIDTH = 440
    MIN_HEIGHT = 76
    MAX_HEIGHT = 380

    def __init__(self, text, parent=None):
        super().__init__(parent)

        from PyQt6.QtWidgets import QPlainTextEdit, QFrame
        from PyQt6.QtGui import QFont, QFontMetrics, QTextDocument, QTextOption, QColor

        # Get current theme colors from parent
        bg_color = '#1A1A1A'
        text_color = '#E0E0E0'
        border_color = '#505050'
        scrollbar_bg = '#1A1A1A'
        scrollbar_handle = '#404040'
        hover_bg = '#3A3A3A'
        is_light = False
        try:
            if parent and hasattr(parent, 'themes_manager'):
                colors = parent.themes_manager.get_theme_colors()
                bg_color = colors.get('header', bg_color)
                text_color = colors.get('card_text', colors.get('text_primary', text_color))
                border_color = colors.get('input_border', colors.get('primary', border_color))
                scrollbar_bg = colors.get('scrollbar_bg', bg_color)
                scrollbar_handle = colors.get('scrollbar_handle', border_color)
                hover_bg = colors.get('button_hover', colors.get('element_hover', hover_bg))
                is_light = (parent.themes_manager.get_icons_folder() == 'light')
        except Exception:
            pass

        if not is_light:
            bg_qc = QColor(bg_color)
            if bg_qc.isValid() and bg_qc.lightness() > 140:
                is_light = True

        self._language = getattr(parent, 'language', 'en') if parent else 'en'
        self._is_light_theme = is_light
        self._menu_bg = bg_color
        self._menu_border = border_color
        self._menu_fg = '#000000' if is_light else '#FFFFFF'
        self._menu_fg_disabled = 'rgba(0, 0, 0, 100)' if is_light else 'rgba(255, 255, 255, 110)'
        hover_qc = QColor(hover_bg)
        if is_light and (not hover_qc.isValid() or hover_qc.lightness() < 110):
            hover_bg = 'rgba(0, 0, 0, 25)'
        elif not is_light and (not hover_qc.isValid() or hover_qc.lightness() > 150):
            hover_bg = 'rgba(255, 255, 255, 35)'
        self._menu_hover = hover_bg

        # Close X uses the same border/primary theme color at 50% opacity (100% on hover)
        bc = QColor(border_color)
        if not bc.isValid():
            bc = QColor('#808080')
        close_color_50 = f"rgba({bc.red()}, {bc.green()}, {bc.blue()}, 128)"
        close_color_100 = f"rgb({bc.red()}, {bc.green()}, {bc.blue()})"

        # Configure frameless popup window (closes on focus loss / click outside)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Popup
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        container = QWidget()
        container.setObjectName("text_preview_container")
        container.setStyleSheet(f"""
            QWidget#text_preview_container {{
                background-color: {bg_color};
                border: 1px solid {border_color};
                border-radius: 12px;
            }}
        """)

        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(14, 6, 8, 12)
        container_layout.setSpacing(2)

        # Top-right close button (50% opacity at rest, 100% on hover)
        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(0)
        top_bar.addStretch()

        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("text_preview_close")
        self.close_btn.setFixedSize(20, 20)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setStyleSheet(f"""
            QPushButton#text_preview_close {{
                background-color: transparent;
                color: {close_color_50};
                border: none;
                font-size: 14px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton#text_preview_close:hover {{
                background-color: transparent;
                color: {close_color_100};
            }}
        """)
        self.close_btn.clicked.connect(self.close)
        top_bar.addWidget(self.close_btn)
        container_layout.addLayout(top_bar)

        self.text_view = QPlainTextEdit()
        self.text_view.setObjectName("text_preview_edit")
        self.text_view.setReadOnly(True)
        self.text_view.setFrameShape(QFrame.Shape.NoFrame)
        self.text_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.text_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.text_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.text_view.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.text_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.text_view.customContextMenuRequested.connect(self._show_context_menu)

        font = QFont()
        font.setPixelSize(13)
        self.text_view.setFont(font)
        self.text_view.setPlainText(text)

        self.text_view.setStyleSheet(f"""
            QPlainTextEdit#text_preview_edit {{
                background-color: transparent;
                color: {text_color};
                border: none;
                padding: 0px;
                selection-background-color: {border_color};
            }}
            QScrollBar:vertical {{
                background: {scrollbar_bg};
                width: 6px;
                margin: 2px 0px 2px 4px;
                border-radius: 3px;
            }}
            QScrollBar::handle:vertical {{
                background: {scrollbar_handle};
                min-height: 24px;
                border-radius: 3px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
        """)

        container_layout.addWidget(self.text_view)
        layout.addWidget(container)

        # Compute adaptive dialog dimensions using QTextDocument (pixel-accurate height)
        fm = QFontMetrics(font)
        lines = text.splitlines() or [text]
        longest_line_px = max((fm.horizontalAdvance(line) for line in lines[:200]), default=self.MIN_WIDTH)
        outer_h_padding = 16 + 22 + 16  # dialog margins + container margins + scrollbar room
        dialog_width = max(self.MIN_WIDTH, min(self.MAX_WIDTH, longest_line_px + outer_h_padding))

        doc = QTextDocument()
        doc.setDefaultFont(font)
        text_option = QTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(text_option)
        doc.setPlainText(text)
        inner_width = max(120, dialog_width - outer_h_padding)
        doc.setTextWidth(inner_width)
        content_height = int(math.ceil(doc.size().height()))

        outer_v_padding = 16 + 18 + 22 + 12  # dialog + container margins + close bar + buffer
        dialog_height = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, content_height + outer_v_padding))

        self.setFixedSize(dialog_width, dialog_height)
        self._center_on_cursor()

    def _center_on_cursor(self):
        """Position dialog near mouse cursor without going off screen."""
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtGui import QCursor

        cursor_pos = QCursor.pos()
        screen = QApplication.screenAt(cursor_pos) or QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QApplication.primaryScreen().geometry()

        x = cursor_pos.x() - self.width() // 2
        y = cursor_pos.y() - self.height() // 2

        if x < geo.x() + 10:
            x = geo.x() + 10
        elif x + self.width() > geo.x() + geo.width() - 10:
            x = geo.x() + geo.width() - self.width() - 10

        if y < geo.y() + 10:
            y = geo.y() + 10
        elif y + self.height() > geo.y() + geo.height() - 10:
            y = geo.y() + geo.height() - self.height() - 10

        self.move(x, y)

    def _build_copy_icon(self, color_str, alpha=255):
        """Draw a crisp themed copy icon matching the active dark/light contrast."""
        from PyQt6.QtGui import QColor, QPen

        size = 16
        dpr = 2.0
        px = int(size * dpr)
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.transparent)
        pm.setDevicePixelRatio(dpr)

        c = QColor(color_str)
        c.setAlpha(alpha)

        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(c, 1.4)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Back sheet (top-left)
        painter.drawRoundedRect(QRectF(2.5, 2.0, 7.5, 9.0), 1.5, 1.5)
        # Front sheet (bottom-right)
        painter.setBrush(QColor(self._menu_bg))
        painter.drawRoundedRect(QRectF(5.5, 5.0, 7.5, 9.0), 1.5, 1.5)
        painter.end()
        return pm

    def _show_context_menu(self, pos):
        """Show a localized, high-contrast right-click menu with Copy only."""
        from PyQt6.QtWidgets import QMenu

        menu = QMenu(self.text_view)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {self._menu_bg};
                color: {self._menu_fg};
                border: 1px solid {self._menu_border};
                border-radius: 6px;
                padding: 4px;
            }}
            QMenu::item {{
                background-color: transparent;
                color: {self._menu_fg};
                padding: 6px 16px 6px 10px;
                border-radius: 4px;
            }}
            QMenu::item:selected {{
                background-color: {self._menu_hover};
                color: {self._menu_fg};
            }}
            QMenu::item:disabled {{
                color: {self._menu_fg_disabled};
                background-color: transparent;
            }}
        """)

        copy_label = "Copiar" if self._language == 'es' else "Copy"
        icon = QIcon()
        icon.addPixmap(self._build_copy_icon(self._menu_fg, 255), QIcon.Mode.Normal)
        icon.addPixmap(self._build_copy_icon(self._menu_fg, 105), QIcon.Mode.Disabled)

        copy_action = menu.addAction(icon, copy_label)
        copy_action.setEnabled(self.text_view.textCursor().hasSelection())
        copy_action.triggered.connect(self.text_view.copy)

        menu.exec(self.text_view.mapToGlobal(pos))

    def keyPressEvent(self, event):
        """Close with Escape."""
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class QrSecurityAlertDialog(QDialog):
    """Petra-styled warning dialog shown before opening risky Linux QR URLs."""

    TRANSLATIONS = {
        'es': {
            'title': 'Advertencia de seguridad',
            'ext_body': (
                'Este enlace de código QR apunta a un archivo que podría ser '
                'peligroso para tu equipo ({indicator}).\n\n'
                '¿Seguro que deseas abrirlo?'
            ),
            'scheme_body': (
                'Este código QR contiene un enlace potencialmente peligroso '
                '({indicator}).\n\nPor seguridad, no se recomienda abrirlo.'
            ),
            'cancel': 'Cancelar',
            'close': 'Cerrar',
            'open_anyway': 'Abrir de todas formas',
        },
        'en': {
            'title': 'Security Warning',
            'ext_body': (
                'This QR code link points to a file that could harm your '
                'system ({indicator}).\n\n'
                'Are you sure you want to open it?'
            ),
            'scheme_body': (
                'This QR code contains a potentially dangerous link '
                '({indicator}).\n\nFor your safety, opening it is not recommended.'
            ),
            'cancel': 'Cancel',
            'close': 'Close',
            'open_anyway': 'Open anyway',
        },
    }

    def __init__(self, url, reason, indicator, parent=None):
        super().__init__(parent)

        from PyQt6.QtWidgets import QPlainTextEdit, QFrame
        from PyQt6.QtGui import QColor, QFont, QTextDocument, QTextOption

        lang = getattr(parent, 'language', 'es') if parent else 'es'
        t = self.TRANSLATIONS.get(lang, self.TRANSLATIONS['es'])

        bg_color = '#1A1A1A'
        text_color = '#E0E0E0'
        border_color = '#505050'
        button_bg = '#2A2A2A'
        button_hover = '#3A3A3A'
        scrollbar_bg = '#1A1A1A'
        scrollbar_handle = '#404040'
        icons_folder = 'dark'
        theme_id = None
        try:
            if parent and hasattr(parent, 'themes_manager'):
                theme_id = getattr(parent, 'theme', None)
                colors = parent.themes_manager.get_theme_colors(theme_id)
                bg_color = colors.get('settings_window', colors.get('header', bg_color))
                text_color = colors.get('settings_text', colors.get('text_primary', text_color))
                border_color = colors.get('input_border', colors.get('primary', border_color))
                button_bg = colors.get('button_bg', button_bg)
                button_hover = colors.get('button_hover', button_hover)
                scrollbar_bg = colors.get('scrollbar_bg', bg_color)
                scrollbar_handle = colors.get('scrollbar_handle', border_color)
                icons_folder = parent.themes_manager.get_icons_folder(theme_id)
        except Exception:
            pass

        is_light = (icons_folder == 'light')
        if not is_light:
            bg_qc = QColor(bg_color)
            if bg_qc.isValid() and bg_qc.lightness() > 140:
                is_light = True
        btn_text = '#000000' if is_light else '#FFFFFF'

        dialog_width = 410
        self.setModal(True)
        self.setFixedWidth(dialog_width)
        self.setWindowTitle(t['title'])
        self.setObjectName("QrSecurityAlertDialog")
        self.setStyleSheet(f"""
            QDialog#QrSecurityAlertDialog {{
                background-color: {bg_color};
                color: {text_color};
            }}
            QLabel {{
                color: {text_color};
                background: transparent;
            }}
            QPushButton {{
                background-color: {button_bg};
                color: {btn_text};
                border: 1px solid {border_color};
                border-radius: 6px;
                padding: 7px 14px;
                font-size: 13px;
            }}
            QPushButton:hover {{
                background-color: {button_hover};
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        # Alert icon (icons/{dark|light}/alert.png)
        alert_icon_path = Path(__file__).parent.parent / 'icons' / icons_folder / 'alert.png'
        if alert_icon_path.exists():
            pm = QPixmap(str(alert_icon_path))
            if not pm.isNull():
                dpr = 2.0
                px = int(40 * dpr)
                scaled_pm = pm.scaled(
                    px, px,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                scaled_pm.setDevicePixelRatio(dpr)
                icon_lbl = QLabel()
                icon_lbl.setPixmap(scaled_pm)
                icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                layout.addWidget(icon_lbl)

        # Warning body text
        body_key = 'scheme_body' if reason == 'dangerous_scheme' else 'ext_body'
        body = QLabel(t[body_key].format(indicator=indicator or ''))
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)
        body.setStyleSheet(f"color: {text_color}; font-size: 13px; background: transparent;")
        layout.addWidget(body)

        # Read-only URL display box (selectable for Ctrl+C, NO right-click menu, adaptive height)
        url_str = str(url)
        url_font = QFont()
        url_font.setPixelSize(12)

        url_box = QPlainTextEdit()
        url_box.setReadOnly(True)
        url_box.setFont(url_font)
        url_box.setPlainText(url_str)
        url_box.setFrameShape(QFrame.Shape.NoFrame)
        url_box.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        url_box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        url_box.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        url_box.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        url_box.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        url_box.document().setDocumentMargin(0)

        # Measure wrapped URL height accurately so box hugs the text with clean margins
        box_outer_margin_x = 4
        inner_pad_x = 10
        inner_pad_y = 8
        inner_text_width = max(140, dialog_width - 44 - (box_outer_margin_x * 2) - (inner_pad_x * 2) - 8)
        doc = QTextDocument()
        doc.setDocumentMargin(0)
        doc.setDefaultFont(url_font)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(opt)
        doc.setPlainText(url_str)
        doc.setTextWidth(inner_text_width)
        text_h = int(math.ceil(doc.size().height()))
        box_height = max(34, min(124, text_h + (inner_pad_y * 2) + 6))
        url_box.setFixedHeight(box_height)

        url_box.setStyleSheet(f"""
            QPlainTextEdit {{
                background-color: rgba(128, 128, 128, 28);
                color: {text_color};
                border: 1px solid {border_color};
                border-radius: 6px;
                padding: {inner_pad_y}px {inner_pad_x}px;
                font-size: 12px;
                selection-background-color: {border_color};
            }}
            QScrollBar:vertical {{
                background: {scrollbar_bg};
                width: 6px;
                margin: 2px 0px 2px 2px;
                border-radius: 3px;
            }}
            QScrollBar::handle:vertical {{
                background: {scrollbar_handle};
                min-height: 20px;
                border-radius: 3px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
        """)

        url_wrapper = QWidget()
        url_wrapper.setStyleSheet("background: transparent;")
        url_wrapper_layout = QVBoxLayout(url_wrapper)
        url_wrapper_layout.setContentsMargins(box_outer_margin_x, 2, box_outer_margin_x, 2)
        url_wrapper_layout.setSpacing(0)
        url_wrapper_layout.addWidget(url_box)
        layout.addWidget(url_wrapper)

        # Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()

        if reason == 'dangerous_scheme':
            close_btn = QPushButton(t['close'])
            close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            close_btn.setDefault(True)
            close_btn.clicked.connect(self.reject)
            btn_row.addWidget(close_btn)
        else:
            cancel_btn = QPushButton(t['cancel'])
            cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            cancel_btn.setDefault(True)
            cancel_btn.clicked.connect(self.reject)

            open_btn = QPushButton(t['open_anyway'])
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.clicked.connect(self.accept)

            btn_row.addWidget(cancel_btn)
            btn_row.addWidget(open_btn)

        btn_row.addStretch()
        layout.addLayout(btn_row)
        self.adjustSize()


class FirstRunLoadingDialog(QDialog):
    def __init__(self, parent=None, lang='es'):
        super().__init__(parent)
        self.setFixedSize(200, 200)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        container = QWidget()
        container.setObjectName("loading_container")
        container.setStyleSheet("""
            QWidget#loading_container {
                background-color: transparent;
            }
        """)
        container_layout = QVBoxLayout(container)
        container_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        from PyQt6.QtGui import QPixmap
        icon_path = Path(__file__).parent.parent / "icons" / "dark" / "code.png"
        self._original_pixmap = QPixmap(str(icon_path))
        if self._original_pixmap.isNull():
            icon_path = Path(__file__).parent.parent / "icons" / "petra.png"
            self._original_pixmap = QPixmap(str(icon_path))
            
        self._base_size = QSize(80, 80)
        
        self.icon_label = QLabel()
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setFixedSize(120, 120)
        container_layout.addWidget(self.icon_label)
        
        layout.addWidget(container)
        
        self._hb_scale = 1.0
        self._hb_phase = 0
        self._hb_pause_count = 0
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(25)
        self._anim_timer.timeout.connect(self._tick_heartbeat)
        self._anim_timer.start()
        
        self._apply_scale(1.0)

    def _tick_heartbeat(self):
        speed = 0.02
        if self._hb_phase == 0:
            self._hb_scale += speed
            if self._hb_scale >= 1.2:
                self._hb_scale = 1.2
                self._hb_phase = 1
        elif self._hb_phase == 1:
            self._hb_scale -= speed
            if self._hb_scale <= 0.85:
                self._hb_scale = 0.85
                self._hb_phase = 2
        elif self._hb_phase == 2:
            self._hb_scale += speed
            if self._hb_scale >= 1.0:
                self._hb_scale = 1.0
                self._hb_phase = 3
                self._hb_pause_count = 0
        elif self._hb_phase == 3:
            self._hb_pause_count += 1
            if self._hb_pause_count >= 20:
                self._hb_phase = 0
        self._apply_scale(self._hb_scale)

    def _apply_scale(self, scale):
        if not self._original_pixmap.isNull():
            from PyQt6.QtCore import QSize, Qt
            new_w = max(1, int(self._base_size.width() * scale))
            new_h = max(1, int(self._base_size.height() * scale))
            scaled_size = QSize(new_w, new_h)
            
            scaled_pixmap = self._original_pixmap.scaled(
                scaled_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.icon_label.setPixmap(scaled_pixmap)