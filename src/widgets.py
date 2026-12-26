from PyQt6.QtWidgets import (QLineEdit, QPushButton, QFrame, QVBoxLayout, 
                             QHBoxLayout, QLabel, QWidget, QSizePolicy)
from PyQt6.QtCore import Qt, QPropertyAnimation, QEasingCurve, QTimer, QRect, QEvent, pyqtSignal, QSize, QLocale
from PyQt6.QtGui import QPainter, QPen, QColor, QIcon, QPixmap, QPainterPath
from datetime import datetime
import re
import html
from pathlib import Path

class ShortcutEdit(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(False)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self.clear()
            return

        mods = []
        m = event.modifiers()
        if m & Qt.KeyboardModifier.MetaModifier:
            mods.append('Super')
        if m & Qt.KeyboardModifier.ControlModifier:
            mods.append('Control')
        if m & Qt.KeyboardModifier.AltModifier:
            mods.append('Alt')
        if m & Qt.KeyboardModifier.ShiftModifier:
            mods.append('Shift')

        key = event.key()
        if key in (
            Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Meta,
            Qt.Key.Key_Super_L, Qt.Key.Key_Super_R
        ):
            if mods:
                self.setText(' + '.join(mods))
            return

        key_name = self._key_name_from_event(event)
        parts = mods + ([key_name] if key_name else [])
        if parts:
            self.setText(' + '.join(parts))
        else:
            super().keyPressEvent(event)

    def _key_name_from_event(self, event):
        key = event.key()
        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            return chr(key).lower()
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            return chr(key)
        mapping = {
            Qt.Key.Key_Space: 'space',
            Qt.Key.Key_Return: 'Return',
            Qt.Key.Key_Enter: 'Return',
            Qt.Key.Key_Escape: 'Escape',
            Qt.Key.Key_Tab: 'Tab',
            Qt.Key.Key_Backtab: 'Tab',
            Qt.Key.Key_Left: 'Left',
            Qt.Key.Key_Right: 'Right',
            Qt.Key.Key_Up: 'Up',
            Qt.Key.Key_Down: 'Down',
        }
        return mapping.get(key, event.text() or '')

class ProgressButton(QPushButton):
    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.progress = 0
        self.border_color = "#ff6b35"
        self.is_actively_pressed = False
    
    def setBorderColor(self, color):
        self.border_color = color
        self.update()
    
    def setProgress(self, value):
        self.progress = value
        self.update()
    
    def mousePressEvent(self, event):
        self.is_actively_pressed = True
        self.setProgress(0)
        super().mousePressEvent(event)
    
    def mouseReleaseEvent(self, event):
        self.is_actively_pressed = False
        self.setProgress(0)
        super().mouseReleaseEvent(event)
    
    def paintEvent(self, event):
        super().paintEvent(event)
        
        if self.is_actively_pressed and self.progress > 0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            
            pen = QPen(QColor(self.border_color))
            pen.setWidth(3)
            painter.setPen(pen)
            
            rect = self.rect().adjusted(2, 2, -2, -2)
            span_angle = int((self.progress / 100) * 360 * 16)
            painter.drawArc(rect, -90 * 16, -span_angle)
            
            painter.end()

class ClipItem(QFrame):
    clicked = pyqtSignal(str)
    double_clicked = pyqtSignal(str)
    delete_requested = pyqtSignal()
    pin_toggled = pyqtSignal()
    image_preview_requested = pyqtSignal(str)  # Signal to request image preview
    text_preview_requested = pyqtSignal(str)   # Signal to request long text preview
    qr_link_clicked = pyqtSignal(str)          # Signal to open/validate a QR URL
    
    rename_requested = pyqtSignal(str, str)
    
    def __init__(self, content, item_type, timestamp, pinned=False, main_window=None, display_name=None, qr_text=None):
        super().__init__()
        self.content = content
        self.item_type = item_type
        self.timestamp = timestamp
        self.pinned = pinned
        self.main_window = main_window
        self.display_name = display_name
        self.qr_text = qr_text
        self._qr_is_url = False
        self._is_qr_text_truncated = False
        self._suppress_next_click = False
        self.setup_ui()
        
    def setup_ui(self):
        self.setObjectName("clip_item")
        # Allow hover pseudo-state to work reliably and ensure stylesheet backgrounds are painted
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # Ensure default dynamic states exist (strings so stylesheet matches)
        self.setProperty('copied', 'false')
        self.setProperty('hover', 'false')
        self.setProperty('pressed', 'false')
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(70)
        self.setMaximumHeight(70)
        self.setMaximumWidth(485)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        
        # Icon
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(40, 40)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        # FOR IMAGES: show thumbnail preview and make clickable
        has_img = (
            self.item_type == "image"
            and self.main_window
            and hasattr(self.main_window, 'image_store')
            and self.main_window.image_store.has_image(self.content)
        )
        if has_img:
            self.setup_image_thumbnail(self.icon_label)
            # Make thumbnail clickable to open preview
            self.icon_label.setCursor(Qt.CursorShape.PointingHandCursor)
            self.icon_label.mousePressEvent = self._on_thumbnail_click
        else:
            # For other types, use normal icon
            icon_loaded = False
            try:
                # Get icons folder from theme
                icons_folder = 'dark'  # default
                if self.main_window and hasattr(self.main_window, 'themes_manager'):
                    icons_folder = self.main_window.themes_manager.get_icons_folder()
                icons_dir = Path(__file__).parent.parent / 'icons' / icons_folder
                icon_files = {
                    "text": "texts.png",
                    "url": "links.png", 
                    "image": "images.png",
                    "emoji": "emojis.png",
                    "color": "colors.png",
                    "command": "console.png"
                }
                icon_file = icon_files.get(self.item_type)
                if icon_file:
                    icon_path = icons_dir / icon_file
                    if icon_path.exists():
                        pixmap = QPixmap(str(icon_path))
                        if not pixmap.isNull():
                            self.icon_label.setPixmap(pixmap.scaled(24, 24, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                            self.icon_label.setStyleSheet("background-color: transparent;")
                            icon_loaded = True
            except Exception:
                pass

            if not icon_loaded:
                if self.item_type == "color":
                    bg_color = self.content if self.content.startswith("#") else "#3d2a4d"
                    self.icon_label.setStyleSheet(f"""
                        background-color: {bg_color};
                        border-radius: 6px;
                        border: 1px solid rgba(255, 255, 255, 0.2);
                    """)
                else:
                    self.icon_label.setStyleSheet("""
                        background-color: transparent;
                        border-radius: 6px;
                        border: none;
                    """)
        
        content_layout = QVBoxLayout()
        content_layout.setSpacing(2)
        content_layout.setContentsMargins(0, 0, 0, 0)
        
        self.text_label = self.create_text_label()
        
        # For truncated long texts (showing "..."), clicking the left icon opens text preview
        if not has_img and self.item_type != "image" and getattr(self, '_is_text_truncated', False):
            self.icon_label.setCursor(Qt.CursorShape.PointingHandCursor)
            self.icon_label.mousePressEvent = self._on_text_icon_click
            self.icon_label.mouseReleaseEvent = self._on_text_icon_release
        
        # Add QLineEdit for renaming (hidden by default)
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("clip_name_edit")
        self.name_edit.hide()
        self.name_edit.editingFinished.connect(self._on_rename_finished)
        self.name_edit.textChanged.connect(self._adjust_edit_width)
        self.name_edit.setStyleSheet("background: transparent; border: 1px solid #BB86FC; color: white; border-radius: 4px; padding: 2px;")
        self.name_edit.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        
        time_label = self.create_time_label()
        
        content_layout.addWidget(self.text_label)
        content_layout.addWidget(self.name_edit)
        content_layout.addWidget(time_label)
        
        layout.addWidget(self.icon_label)
        layout.addLayout(content_layout, 1)

        # background overlay for hover/copy visuals (starts hidden)
        self._bg = QWidget(self)
        self._bg.setObjectName('clip_item_bg')
        self._bg.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._bg.setGeometry(self.rect())
        self._bg.lower()
        self._bg.hide()

        self.setup_action_buttons(layout)

        self.setLayout(layout)

        # Install eventFilter on all child widgets so hover over children still updates parent
        for child in self.findChildren(QWidget):
            try:
                if child is not self._bg and child is not self.actions_widget:
                    child.installEventFilter(self)
            except Exception:
                pass

    # hover/press state is handled by final event handlers and overlay background

    def paintEvent(self, event):
        # Draw background according to state so hover/fill is always visible
        try:
            colors = None
            if self.main_window and hasattr(self.main_window, 'themes_manager'):
                try:
                    colors = self.main_window.themes_manager.get_theme_colors()
                except Exception:
                    colors = None

            # fallback colors
            def c(key, fallback):
                if colors and key in colors:
                    return colors[key]
                return fallback

            is_copied = (self.property('copied') == 'true')
            is_hover = (self.property('hover') == 'true')
            is_pressed = (self.property('pressed') == 'true')

            def _make_translucent_color_string(s, alpha=0.18):
                """Return an rgba(...) string for color s with given alpha (0..1).
                If s is already rgba(...) it will adjust the alpha."""
                try:
                    if isinstance(s, QColor):
                        r = s.red(); g = s.green(); b = s.blue()
                    else:
                        if isinstance(s, str) and s.startswith('rgba'):
                            # attempt parse and override alpha
                            parts = s[s.find('(')+1:s.find(')')].split(',')
                            r = int(parts[0].strip()); g = int(parts[1].strip()); b = int(parts[2].strip())
                        else:
                            qc = QColor(s)
                            if not qc.isValid():
                                qc = QColor('#000000')
                            r = qc.red(); g = qc.green(); b = qc.blue()
                    a = max(0, min(1, alpha))
                    return f'rgba({r}, {g}, {b}, {a})'
                except Exception:
                    return f'rgba(0, 0, 0, {max(0, min(1, alpha))})'

            if is_copied:
                if is_pressed:
                    # copied pressed -> reuse element_click so there are no dependencies
                    bg = c('element_click', '#8A5CEA')
                elif is_hover:
                    # use the single hover source for consistency
                    bg = c('clip_hover_bg', '#00D6D6')
                else:
                    # default copied state: use a subtle translucent tint so it does not
                    # look identical to hover (prevents the "persistent hover" feeling)
                    base = c('clip_hover_bg', '#00D6D6')
                    # produce a translucent rgba color for paint
                    bg = _make_translucent_color_string(base, alpha=0.18)
            else:
                if is_pressed:
                    bg = c('element_click', '#8A5CEA')
                elif is_hover:
                    bg = c('clip_hover_bg', '#00D6D6')
                else:
                    bg = None

            # paint rounded rect background (fill full area — no border used)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if bg:
                # overlay should cover the full widget (no border inset)
                inset = 0
                inner = self.rect().adjusted(inset, inset, -inset, -inset)

                # parse color or rgba
                def parse_color_string(s):
                    try:
                        if s.startswith('rgba'):
                            # rgba(r,g,b,a)
                            parts = s[s.find('(')+1:s.find(')')].split(',')
                            r = int(parts[0].strip())
                            g = int(parts[1].strip())
                            b = int(parts[2].strip())
                            a = float(parts[3].strip())
                            qc = QColor(r, g, b, int(a * 255))
                            return qc
                        else:
                            qc = QColor(s)
                            if not qc.isValid():
                                return QColor('#000000')
                            return qc
                    except Exception:
                        return QColor('#000000')

                brush = parse_color_string(bg) if isinstance(bg, str) else QColor('#000000')
                painter.setBrush(brush)
                painter.setPen(Qt.PenStyle.NoPen)
                radius = 10
                path = QPainterPath()
                path.addRoundedRect(inner, radius, radius)
                painter.fillPath(path, brush)

            # keyboard selection no longer draws a border; selection uses the
            # existing hover overlay (the 'hover' property) so visuals match
            # mouse hover. The 'selected' property remains for semantic state
            # but the painting is delegated to _update_background which handles
            # hover/copy/pressed overlays.
            painter.end()
        except Exception:
            pass

        super().paintEvent(event)
    
    def setup_image_thumbnail(self, icon_label):
        try:
            cache_key = f"thumb_{self.content}"
            if not hasattr(self.main_window, '_thumbnail_cache'):
                self.main_window._thumbnail_cache = {}
            
            if cache_key in self.main_window._thumbnail_cache:
                rounded = self.main_window._thumbnail_cache[cache_key]
            else:
                from PyQt6.QtCore import QRectF
                img = self.main_window.image_store.load_image(self.content)
                original = QPixmap.fromImage(img) if img is not None else QPixmap()
                if not original.isNull():
                    rounded = QPixmap(40, 40)
                    rounded.fill(Qt.GlobalColor.transparent)
                    
                    painter = QPainter(rounded)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    
                    path = QPainterPath()
                    path.addRoundedRect(QRectF(0, 0, 40, 40), 6, 6)
                    painter.setClipPath(path)
                    
                    scaled = original.scaled(40, 40, Qt.AspectRatioMode.KeepAspectRatioByExpanding, 
                                            Qt.TransformationMode.FastTransformation)
                    
                    x = (scaled.width() - 40) // 2
                    y = (scaled.height() - 40) // 2
                    painter.drawPixmap(-x, -y, scaled)
                    painter.end()
                    
                    self.main_window._thumbnail_cache[cache_key] = rounded
                else:
                    self.set_default_icon_style(icon_label)
                    rounded = None
            
            if rounded:
                icon_label.setPixmap(rounded)
                icon_label.setStyleSheet("background-color: transparent;")
            else:
                self.set_default_icon_style(icon_label)
        except Exception as e:
            self.set_default_icon_style(icon_label)
    
    def _on_thumbnail_click(self, event):
        """Maneja el clic en la miniatura de imagen para abrir vista previa.
        
        Emite la señal image_preview_requested y detiene la propagación del evento
        para evitar que se active el clic del ClipItem.
        """
        if event.button() == Qt.MouseButton.LeftButton:
            # Emit signal so main window opens preview dialog
            self.image_preview_requested.emit(self.content)
            # Stop propagation so item is not copied
            event.accept()

    def _on_text_icon_click(self, event):
        """Maneja el clic en el ícono izquierdo para abrir vista previa de texto largo."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.text_preview_requested.emit(self.content)
            event.accept()

    def _on_text_icon_release(self, event):
        """Evita que la liberación del clic en el ícono copie el elemento."""
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()

    def _on_qr_link_activated(self, _href):
        """Route QR URL clicks through the main window security filter."""
        self._suppress_next_click = True
        self.qr_link_clicked.emit(self.qr_text or _href)
        QTimer.singleShot(0, lambda: setattr(self, '_suppress_next_click', False))
    
    def create_text_label(self):
        self._is_text_truncated = False
        self._qr_is_url = False
        self._is_qr_text_truncated = False
        url_re = re.compile(r'((?:https?://|ftp://|www\.|\b(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?:/[^\s]*)?))', re.IGNORECASE)
        render_as_link = False
        try:
            # Only render as link if URL type, never for normal images
            if self.item_type == "url" or (hasattr(self, 'main_window') and getattr(self.main_window, 'current_filter', None) == 'url'):
                render_as_link = True
        except Exception:
            pass
            
        # Get link color from current theme
        link_color = '#BB86FC'  # default purple
        if self.main_window and hasattr(self.main_window, 'themes_manager'):
            try:
                link_color = self.main_window.themes_manager.get_current_theme()['colors']['link_color']
            except Exception:
                pass
        
        # Images with a decoded QR display the QR payload (URL link or text)
        if self.item_type == "image" and self.qr_text:
            from qr_decoder import is_qr_url, normalize_qr_url
            qr_str = str(self.qr_text).strip()
            if is_qr_url(qr_str):
                self._qr_is_url = True
                href = normalize_qr_url(qr_str)
                display_url = qr_str if len(qr_str) <= 45 else qr_str[:42] + "..."
                html_text = f'<a href="{html.escape(href)}" style="color: {link_color}; text-decoration: none;">{html.escape(display_url)}</a>'
                text_label = QLabel(html_text)
                text_label.setObjectName("clip_text_link")
                text_label.setTextFormat(Qt.TextFormat.RichText)
                text_label.setOpenExternalLinks(False)
                text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                text_label.setWordWrap(False)
                text_label.linkActivated.connect(self._on_qr_link_activated)
            else:
                cleaned_qr = qr_str.replace('\n', ' ').strip()
                self._is_qr_text_truncated = len(cleaned_qr) > 43
                truncated_text = self.truncate_text(qr_str, 43)
                text_label = QLabel(truncated_text)
                text_label.setObjectName("clip_text_normal")
                text_label.setWordWrap(False)
                text_label.setTextFormat(Qt.TextFormat.PlainText)
                text_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

            if self.main_window and hasattr(self.main_window, 'themes_manager'):
                self.main_window.themes_manager.apply_theme_to_widget(text_label)

            if self._qr_is_url or self._is_qr_text_truncated:
                text_label.setCursor(Qt.CursorShape.PointingHandCursor)

            text_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text_label.setMaximumWidth(text_label.sizeHint().width())
            return text_label

        # For images without QR, extract only filename (without internal timestamp)
        display_content = self.content
        if self.item_type == "image":
            if getattr(self, 'display_name', None):
                display_content = self.display_name
            else:
                parts = self.content.rsplit('_', 3)  # Split by last 3 underscores (timestamp)
                if len(parts) >= 4:
                    display_content = parts[0]  # Only filename with extension
            # Images should never render as link
            render_as_link = False
            
        if render_as_link and url_re.search(display_content):
            def _linkify(match):
                u = match.group(1)
                href = u
                if not re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', u):
                    href = 'http://' + u
                # Truncate visible link text to 45 characters
                if len(u) > 45:
                    self._is_text_truncated = True
                    display_url = u[:42] + "..."
                else:
                    display_url = u
                return f'<a href="{html.escape(href)}" style="color: {link_color}; text-decoration: none;">{html.escape(display_url)}</a>'

            escaped = html.escape(display_content)
            html_text = url_re.sub(lambda m: _linkify(m), escaped)
            text_label = QLabel(html_text)
            text_label.setObjectName("clip_text_link")
            text_label.setTextFormat(Qt.TextFormat.RichText)
            text_label.setOpenExternalLinks(True)
            text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            text_label.setWordWrap(False)
        else:
            # For images, truncate preserving file extension
            if self.item_type == "image":
                truncated_text = self.truncate_image_name(display_content, 40)
            else:
                cleaned_text = display_content.replace('\n', ' ').strip()
                self._is_text_truncated = len(cleaned_text) > 43
                truncated_text = self.truncate_text(display_content, 43)
            text_label = QLabel(truncated_text)
            text_label.setObjectName("clip_text_normal")
            text_label.setWordWrap(False)
            text_label.setTextFormat(Qt.TextFormat.PlainText)
            text_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
            
        # Apply theme to QLabel if theme manager is available
        if self.main_window and hasattr(self.main_window, 'themes_manager'):
            self.main_window.themes_manager.apply_theme_to_widget(text_label)
            
        if self.item_type == "image":
            text_label.setCursor(Qt.CursorShape.PointingHandCursor)

        text_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text_label.setMaximumWidth(text_label.sizeHint().width())
        
        return text_label
    
    def create_time_label(self):
        time_text = self.format_timestamp()
        time_label = QLabel(time_text)
        time_label.setObjectName("clip_time")
        return time_label
    
    def setup_action_buttons(self, layout):
        self.actions_widget = QWidget()
        actions_layout = QHBoxLayout(self.actions_widget)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(4)
        
        self.pin_action_btn = QPushButton("")
        self.pin_action_btn.setObjectName("pin_action_button")
        self.pin_action_btn.setFixedSize(32, 32)
        self.pin_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        
        # Get icons folder from theme
        icons_folder = 'dark'  # default
        if self.main_window and hasattr(self.main_window, 'themes_manager'):
            icons_folder = self.main_window.themes_manager.get_icons_folder()
        icons_dir = Path(__file__).parent.parent / 'icons' / icons_folder
        pin_path = icons_dir / 'pin.png'
        unpin_path = icons_dir / 'unpin.png'
        self._pin_icon = QIcon(str(pin_path)) if pin_path.exists() else None
        self._unpin_icon = QIcon(str(unpin_path)) if unpin_path.exists() else None
        
        # Set initial icon: always show pin.png
        # When hovering over a pinned item's button, it changes to unpin.png
        if self._pin_icon:
            self.pin_action_btn.setIcon(self._pin_icon)
            self.pin_action_btn.setIconSize(QSize(18, 18))
                
        self.pin_action_btn.installEventFilter(self)
        self.pin_action_btn.clicked.connect(self.pin_toggled.emit)
        
        # Try to use the x.png icon for delete if available, fallback to a cross character
        del_icon = icons_dir / 'x.png'
        self.delete_action_btn = QPushButton("✕")
        if del_icon.exists():
            try:
                self.delete_action_btn.setIcon(QIcon(str(del_icon)))
                self.delete_action_btn.setIconSize(QSize(18, 18))
                self.delete_action_btn.setText("")
            except Exception:
                pass
        self.delete_action_btn.setObjectName("delete_action_button")
        self.delete_action_btn.setFixedSize(32, 32)
        self.delete_action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_action_btn.clicked.connect(self.delete_requested.emit)
        
        # Place pin button inside compact actions widget (right-most)
        actions_layout.addWidget(self.pin_action_btn)

        # Add delete button and the compact actions widget to the item layout
        # in that order so the visual order is: [delete] [pin/unpin]
        layout.addWidget(self.delete_action_btn)
        layout.addWidget(self.actions_widget)

        # Initially hide action buttons; show on hover only.
        # Exception: if item is already pinned, show the pin button.
        try:
            self.delete_action_btn.hide()
            if self.pinned:
                self.actions_widget.show()
            else:
                self.actions_widget.hide()
        except Exception:
            pass
    
    def get_icon_style(self):
        if self.item_type == "color":
            return ("", self.content if self.content.startswith("#") else "#3d2a4d")
        elif self.item_type == "url":
            return ("", "transparent")
        elif self.item_type == "image":
            return ("", "transparent")
        elif self.item_type == "emoji":
            return ("", "transparent")
        else:
            return ("", "transparent")
    
    def set_default_icon_style(self, icon_label):
        if self.item_type == "color":
            bg_color = self.content if self.content.startswith("#") else "#3d2a4d"
            icon_label.setStyleSheet(f"""
                background-color: {bg_color};
                border-radius: 6px;
                border: 1px solid rgba(255, 255, 255, 0.2);
            """)
        else:
            icon_label.setStyleSheet("""
                background-color: transparent;
                border-radius: 6px;
                border: none;
            """)
    
    def truncate_text(self, text, max_len):
        text = text.replace('\n', ' ').strip()
        return text[:max_len] + "..." if len(text) > max_len else text
    
    def truncate_image_name(self, filename, max_len):
        """Trunca el nombre de imagen preservando la extensión.
        Ejemplo: 'nombre_muy_largo_de_imagen.png' -> 'nombre_muy_largo_de_imag..png'
        """
        filename = filename.replace('\n', ' ').strip()
        if len(filename) <= max_len + 2:  # +2 for the ".."
            return filename
        
        # Extract extension
        if '.' in filename:
            name_part, ext = filename.rsplit('.', 1)
            ext = '.' + ext  # Includes extension dot
        else:
            name_part = filename
            ext = ''
        
        # Calculate how many name characters we can show
        # Final format: truncated_name..ext (two dots + extension with its dot)
        chars_for_name = max_len - len(ext) - 2  # -2 for the ".."
        
        if chars_for_name > 0:
            return name_part[:chars_for_name] + ".." + ext
        else:
            # If extension is too long, only show start with ..
            return filename[:max_len] + ".."
    
    def format_timestamp(self):
        now = datetime.now()
        diff = now - self.timestamp

        if diff.days == 0 and self.timestamp.date() == now.date():
            return self.timestamp.strftime("%-I:%M %p")

        # Determine month-first vs day-first from the system regional locale
        sys_fmt = QLocale.system().dateFormat(QLocale.FormatType.ShortFormat).lower()
        m_pos = sys_fmt.find('m')
        d_pos = sys_fmt.find('d')
        month_first = (m_pos != -1 and d_pos != -1 and m_pos < d_pos)

        # Abbreviate the month dynamically using the app's selected language
        app_lang = getattr(self.main_window, 'language', None) if self.main_window else None
        lang_locale = QLocale(app_lang) if app_lang else QLocale.system()
        month_abbr = lang_locale.monthName(
            self.timestamp.month, QLocale.FormatType.ShortFormat
        ).rstrip('.')
        if month_abbr:
            month_abbr = month_abbr[0].upper() + month_abbr[1:]

        day = self.timestamp.day
        same_year = (self.timestamp.year == now.year)

        if month_first:
            return f"{month_abbr} {day}" if same_year else f"{month_abbr} {day}, {self.timestamp.year}"
        return f"{day} {month_abbr}" if same_year else f"{day} {month_abbr} {self.timestamp.year}"
    
    def _update_background(self):
        """Update background overlay widget based on hover/pressed/copied state and theme colors."""
        try:
            colors = None
            if self.main_window and hasattr(self.main_window, 'themes_manager'):
                try:
                    colors = self.main_window.themes_manager.get_theme_colors()
                except Exception:
                    colors = None

            def getc(k, fallback=None):
                return colors.get(k, fallback) if colors else fallback

            is_copied = (self.property('copied') == 'true')
            is_hover = (self.property('hover') == 'true')
            is_pressed = (self.property('pressed') == 'true')

            bg = None
            def _make_translucent_qss(s, alpha=0.18):
                # produce a CSS rgba string for stylesheet usage
                try:
                    if isinstance(s, str) and s.startswith('rgba'):
                        # override alpha value
                        parts = s[s.find('(')+1:s.find(')')].split(',')
                        r = int(parts[0].strip()); g = int(parts[1].strip()); b = int(parts[2].strip())
                    else:
                        qc = QColor(s)
                        if not qc.isValid():
                            qc = QColor('#000000')
                        r = qc.red(); g = qc.green(); b = qc.blue()
                    return f'rgba({r}, {g}, {b}, {max(0, min(1, alpha))})'
                except Exception:
                    return f'rgba(0, 0, 0, {max(0, min(1, alpha))})'

            if is_copied:
                if is_pressed:
                    # use element_click for the pressed variation
                    bg = getc('element_click', '#8A5CEA')
                elif is_hover:
                    bg = getc('clip_hover_bg', '#00D6D6')
                else:
                    # show a subtle translucent tint when item is copied but not hovered
                    base = getc('clip_hover_bg', '#00D6D6')
                    bg = _make_translucent_qss(base, alpha=0.18)
            else:
                if is_pressed:
                    bg = getc('element_click', '#8A5CEA')
                elif is_hover:
                    bg = getc('clip_hover_bg', '#00D6D6')
                else:
                    bg = None

            if bg:
                # overlay fills the whole widget
                self._bg.setGeometry(self.rect())
                self._bg.setStyleSheet(f"background-color: {bg}; border-radius: 8px;")
                self._bg.show()
            else:
                # fall back to transparent so parent's background shows
                self._bg.setStyleSheet("background-color: transparent; border-radius: 8px;")
                self._bg.hide()
        except Exception:
            try:
                self._bg.setStyleSheet("background-color: transparent; border-radius: 8px;")
                self._bg.hide()
            except Exception:
                pass

    def resizeEvent(self, event):
        try:
            if hasattr(self, '_bg') and self._bg:
                self._bg.setGeometry(self.rect())
        except Exception:
            pass
        super().resizeEvent(event)

    def event(self, event):
        # handle hover enter/leave consistently even if children get mouse events
        try:
            if event.type() == QEvent.Type.HoverEnter:
                self.setProperty('hover', 'true')
                self._update_background()
            elif event.type() == QEvent.Type.HoverLeave:
                self.setProperty('hover', 'false')
                self._update_background()
        except Exception:
            pass
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            try:
                self.setProperty('pressed', 'true')
                self._update_background()
            except Exception:
                pass
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            try:
                self.setProperty('pressed', 'false')
                self._update_background()

                # Ensure hover state is updated after release
                if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                    self.setProperty('hover', 'false')
                    self._update_background()

                if getattr(self, 'pinned', False):
                    self.actions_widget.show()
                else:
                    self.actions_widget.hide()
            except Exception:
                pass
            if getattr(self, '_suppress_next_click', False):
                self._suppress_next_click = False
            else:
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(0, lambda c=self.content: self.clicked.emit(c))
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        """Handle mouse enter event to set hover state."""
        self.setProperty('hover', 'true')
        self._update_background()
        # Show action buttons on hover
        try:
            self.delete_action_btn.show()
            self.actions_widget.show()
        except Exception:
            pass
        super().enterEvent(event)

    def leaveEvent(self, event):
        """Handle mouse leave event to unset hover state."""
        self.setProperty('hover', 'false')
        self._update_background()
        # Hide action buttons when not hovering
        # Exception: keep pin button visible if item is pinned
        try:
            self.delete_action_btn.hide()
            if not self.pinned:
                self.actions_widget.hide()
        except Exception:
            pass
        super().leaveEvent(event)

    def eventFilter(self, obj, event):
        try:
            if obj == getattr(self, 'text_label', None) and self.item_type == "image":
                if self.qr_text:
                    # Renaming is disabled for QR images.
                    # URLs are handled by QLabel.linkActivated; long plain texts open TextPreviewDialog.
                    if not self._qr_is_url and self._is_qr_text_truncated:
                        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                            self.text_preview_requested.emit(self.qr_text)
                            return True
                        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                            return True
                else:
                    if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                        self._start_renaming()
                        return True

            if obj == getattr(self, 'pin_action_btn', None):
                if getattr(self, 'pinned', False):
                    if event.type() == QEvent.Type.Enter:
                        if getattr(self, '_unpin_icon', None):
                            self.pin_action_btn.setIcon(self._unpin_icon)
                            self.pin_action_btn.setIconSize(QSize(18, 18))
                            self.pin_action_btn.update()
                    elif event.type() == QEvent.Type.Leave:
                        if getattr(self, '_pin_icon', None):
                            self.pin_action_btn.setIcon(self._pin_icon)
                            self.pin_action_btn.setIconSize(QSize(18, 18))
                            self.pin_action_btn.update()
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _start_renaming(self):
        """Muestra el campo de texto para renombrar."""
        display_content = self.content
        if getattr(self, 'display_name', None):
            display_content = self.display_name
        else:
            parts = self.content.rsplit('_', 3)
            if len(parts) >= 4:
                display_content = parts[0]
                
        try:
            focus_color = self.main_window.themes_manager.get_theme_colors().get('search_input_focus', '#BB86FC')
        except Exception:
            focus_color = '#BB86FC'
            
        self.name_edit.setStyleSheet(f"background: transparent; border: 1.5px solid {focus_color}; color: white; border-radius: 4px; padding: 2px;")
        
        # Separar nombre y extensión
        if '.' in display_content:
            self._current_extension = display_content.rsplit('.', 1)[1]
            base_name = display_content.rsplit('.', 1)[0]
        else:
            self._current_extension = ""
            base_name = display_content
            
        self.text_label.hide()
        self.name_edit.setText(base_name)
        self._adjust_edit_width()
        self.name_edit.show()
        self.name_edit.setFocus()
        self.name_edit.selectAll()
            
    def _adjust_edit_width(self):
        """Ajusta el ancho del campo de texto según su contenido."""
        fm = self.name_edit.fontMetrics()
        # Calculamos el ancho del texto y le sumamos un margen pequeño
        width = fm.horizontalAdvance(self.name_edit.text()) + 15
        # 300px es un máximo seguro para no empujar los botones cuando hay scrollbar
        self.name_edit.setFixedWidth(min(max(width, 30), 300))
        
    def _on_rename_finished(self):
        """Guarda el nuevo nombre y restaura la etiqueta."""
        if getattr(self, '_renaming', False):
            return
            
        self._renaming = True
        
        new_name = self.name_edit.text().strip()
        self.name_edit.hide()
        
        if new_name:
            from image_store import sanitize_filename
            default_ext = f".{self._current_extension}" if getattr(self, '_current_extension', '') else '.png'
            new_name = sanitize_filename(new_name, default_ext=default_ext)

            self.display_name = new_name
            truncated_text = self.truncate_image_name(self.display_name, 40)
            self.text_label.setText(truncated_text)
            self.text_label.setMaximumWidth(self.text_label.sizeHint().width())
            
            # Emitir señal a la ventana principal para actualizar en disco, memoria y persistir
            self.rename_requested.emit(self.content, self.display_name)
            
        self.text_label.show()
        self._renaming = False
    
    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.content)

    def reset_states(self):
        """Reset hover, copied, and pressed states to their default values."""
        self.setProperty('hover', 'false')
        self.setProperty('copied', 'false')
        self.setProperty('pressed', 'false')
        self._update_background()

    def reset_all_states(self):
        """Reset hover, copied, and pressed states for all ClipItem instances."""
        for child in self.parent().findChildren(ClipItem):
            child.reset_states()

    def reset_states_on_context_change(self):
        """Reset hover, copied, and pressed states when the context changes."""
        self.setProperty('hover', 'false')
        self.setProperty('copied', 'false')
        self.setProperty('pressed', 'false')
        self._update_background()

    def on_context_change(self):
        """Handle context changes (e.g., filter updates) and reset all states."""
        for child in self.parent().findChildren(ClipItem):
            child.reset_states_on_context_change()

    def reset_states_on_filter_change(self):
        """Reset hover, copied, and pressed states for all ClipItem instances when filters change."""
        for child in self.parent().findChildren(ClipItem):
            child.setProperty('hover', 'false')
            child.setProperty('copied', 'false')
            child.setProperty('pressed', 'false')
            child._update_background()

    def on_filter_change(self):
        """Handle filter change and reset all states."""
        self.reset_states_on_filter_change()
        # ...existing code for handling filter change...

    def closeEvent(self, event):
        """Handle window close event and reset states for all ClipItem instances."""
        for child in self.findChildren(ClipItem):
            child.reset_states()
        super().closeEvent(event)


class CopiedToast(QWidget):
    """Lightweight floating banner shown when auto-paste is unavailable.

    Uses the active theme's background and text colors, never steals focus,
    and fades out smoothly before hiding itself automatically.
    """

    MESSAGES = {
        'es': "Elemento copiado al portapapeles",
        'en': "Item copied to clipboard",
    }

    def __init__(self):
        super().__init__(None)
        from PyQt6.QtWidgets import QApplication, QGraphicsOpacityEffect

        self._is_wayland = (
            (QApplication.platformName() or '').lower().startswith('wayland')
            or bool(os.environ.get('WAYLAND_DISPLAY'))
        )

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self._outer_layout = QVBoxLayout(self)
        self._container = QFrame()
        self._container.setObjectName("copied_toast_frame")
        inner = QHBoxLayout(self._container)
        inner.setContentsMargins(16, 10, 16, 10)
        inner.setSpacing(0)

        self._text_label = QLabel()
        self._text_label.setObjectName("copied_toast_text")

        inner.addWidget(self._text_label)

        if self._is_wayland:
            # Wayland ignores move() on top-level windows, so we span the
            # click-through transparent surface across the screen workarea and
            # align the toast pill near the bottom-center above the panel.
            self._outer_layout.setContentsMargins(0, 0, 0, 44)
            self._outer_layout.addStretch()
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch()
            row.addWidget(self._container)
            row.addStretch()
            self._outer_layout.addLayout(row)
        else:
            self._outer_layout.setContentsMargins(6, 6, 6, 6)
            self._outer_layout.addWidget(self._container)

        self._opacity_effect = QGraphicsOpacityEffect(self._container)
        self._opacity_effect.setOpacity(1.0)
        self._container.setGraphicsEffect(self._opacity_effect)

        self._fade_anim = QPropertyAnimation(self._opacity_effect, b"opacity", self)
        self._fade_anim.setDuration(450)
        self._fade_anim.setStartValue(1.0)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._fade_anim.finished.connect(self.hide)

        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._start_fade_out)

    def show_message(self, language='es', theme_colors=None, hold_ms=1200):
        """Display the themed toast near the bottom-center of the screen."""
        from PyQt6.QtWidgets import QApplication

        colors = theme_colors or {}
        bg = colors.get('settings_window') or colors.get('background') or '#1F2025'
        fg = colors.get('text_primary') or colors.get('card_text') or '#FFFFFF'
        border = colors.get('primary') or colors.get('input_border') or fg

        self._container.setStyleSheet(f"""
            QFrame#copied_toast_frame {{
                background-color: {bg};
                border: 2px solid {border};
                border-radius: 12px;
            }}
        """)
        self._text_label.setStyleSheet(
            f"color: {fg}; font-size: 13px; font-weight: 500; background: transparent;"
        )

        msg = self.MESSAGES.get(language, self.MESSAGES['en'])
        self._text_label.setText(msg)

        try:
            screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                if self._is_wayland:
                    self._container.adjustSize()
                    self.setGeometry(geo)
                else:
                    self.adjustSize()
                    x = geo.x() + (geo.width() - self.width()) // 2
                    y = geo.y() + geo.height() - self.height() - 44
                    self.move(x, y)
        except Exception:
            self.adjustSize()

        # Reset any running animation/timer
        self._hold_timer.stop()
        self._fade_anim.stop()
        self._opacity_effect.setOpacity(1.0)

        self.show()
        self.raise_()
        self._hold_timer.start(hold_ms)

    def _start_fade_out(self):
        self._fade_anim.stop()
        self._fade_anim.setStartValue(1.0)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()
