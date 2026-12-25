"""QR code decoding (via zxing-cpp C API) and Linux URL safety filtering.

Zero third-party Python dependencies: loads libZXing.so directly with ctypes
and feeds grayscale QImage bytes straight into ZXing_ReadBarcodes restricted
to QRCode format for fast background decoding (~2-10 ms per image).
"""

import ctypes
import ctypes.util
import os
import re
import threading
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


# ZXing C API constants (from ZXingC.h v2.3.0)
_ZXING_IMAGE_FORMAT_LUM = 0x01000000
_ZXING_FORMAT_QRCODE = 1 << 13
_ZXING_FORMAT_MICRO_QRCODE = 1 << 16
_ZXING_QR_FORMATS = _ZXING_FORMAT_QRCODE | _ZXING_FORMAT_MICRO_QRCODE

# Max image side before downscaling for fast QR scanning
_MAX_SCAN_DIM = 800
_MIN_QR_DIM = 21

# Singleton library state
_lib_lock = threading.Lock()
_zxing_lib = None
_zxing_checked = False


def _candidate_lib_paths():
    """Yield candidate paths for libZXing.so that expose the C API."""
    env_path = os.environ.get("PETRA_ZXING_LIB")
    if env_path:
        yield env_path

    # Flatpak installed module path
    yield "/app/lib/libZXing.so.3"
    yield "/app/lib/libZXing.so"

    # Bundled lib path (e.g. /opt/petra/lib in .deb or local repo lib/)
    repo_root = Path(__file__).resolve().parent.parent
    yield str(repo_root / "lib" / "libZXing.so.3")
    yield str(repo_root / "lib" / "libZXing.so")

    # Local source/dev paths
    yield str(repo_root / ".cache" / "zxing-lib" / "libZXing.so.3")
    yield str(repo_root / ".cache" / "zxing-lib" / "libZXing.so")
    yield str(Path(__file__).resolve().parent / "libZXing.so.3")
    yield str(Path(__file__).resolve().parent / "libZXing.so")

    # System shared library fallback
    found = ctypes.util.find_library("ZXing")
    if found:
        yield found
    yield "libZXing.so.3"
    yield "libZXing.so"


def _configure_zxing(lib):
    """Bind ctypes signatures for the ZXing C API."""
    lib.ZXing_ImageView_new.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    lib.ZXing_ImageView_new.restype = ctypes.c_void_p

    lib.ZXing_ImageView_delete.argtypes = [ctypes.c_void_p]
    lib.ZXing_ImageView_delete.restype = None

    lib.ZXing_ReaderOptions_new.argtypes = []
    lib.ZXing_ReaderOptions_new.restype = ctypes.c_void_p

    lib.ZXing_ReaderOptions_delete.argtypes = [ctypes.c_void_p]
    lib.ZXing_ReaderOptions_delete.restype = None

    lib.ZXing_ReaderOptions_setFormats.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    lib.ZXing_ReaderOptions_setFormats.restype = None

    lib.ZXing_ReaderOptions_setTryHarder.argtypes = [ctypes.c_void_p, ctypes.c_bool]
    lib.ZXing_ReaderOptions_setTryHarder.restype = None

    lib.ZXing_ReaderOptions_setTryRotate.argtypes = [ctypes.c_void_p, ctypes.c_bool]
    lib.ZXing_ReaderOptions_setTryRotate.restype = None

    lib.ZXing_ReaderOptions_setTryInvert.argtypes = [ctypes.c_void_p, ctypes.c_bool]
    lib.ZXing_ReaderOptions_setTryInvert.restype = None

    lib.ZXing_ReaderOptions_setTryDownscale.argtypes = [ctypes.c_void_p, ctypes.c_bool]
    lib.ZXing_ReaderOptions_setTryDownscale.restype = None

    lib.ZXing_ReaderOptions_setMaxNumberOfSymbols.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.ZXing_ReaderOptions_setMaxNumberOfSymbols.restype = None

    lib.ZXing_ReadBarcodes.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.ZXing_ReadBarcodes.restype = ctypes.c_void_p

    lib.ZXing_Barcodes_size.argtypes = [ctypes.c_void_p]
    lib.ZXing_Barcodes_size.restype = ctypes.c_int

    lib.ZXing_Barcodes_at.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.ZXing_Barcodes_at.restype = ctypes.c_void_p

    lib.ZXing_Barcodes_delete.argtypes = [ctypes.c_void_p]
    lib.ZXing_Barcodes_delete.restype = None

    lib.ZXing_Barcode_isValid.argtypes = [ctypes.c_void_p]
    lib.ZXing_Barcode_isValid.restype = ctypes.c_bool

    lib.ZXing_Barcode_text.argtypes = [ctypes.c_void_p]
    lib.ZXing_Barcode_text.restype = ctypes.c_void_p

    lib.ZXing_free.argtypes = [ctypes.c_void_p]
    lib.ZXing_free.restype = None


def _get_zxing_lib():
    """Load and cache libZXing with C API support (thread-safe)."""
    global _zxing_lib, _zxing_checked
    if _zxing_checked:
        return _zxing_lib

    with _lib_lock:
        if _zxing_checked:
            return _zxing_lib

        seen = set()
        for candidate in _candidate_lib_paths():
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            if os.path.sep in candidate and not os.path.exists(candidate):
                continue
            try:
                lib = ctypes.CDLL(candidate)
                if hasattr(lib, "ZXing_ReadBarcodes") and hasattr(lib, "ZXing_ImageView_new"):
                    _configure_zxing(lib)
                    _zxing_lib = lib
                    break
            except OSError:
                continue

        _zxing_checked = True
        return _zxing_lib


def is_qr_decoder_available() -> bool:
    """Return True if libZXing C API is loaded and ready."""
    return _get_zxing_lib() is not None


def _decode_gray_qimage(lib, gray_img):
    """Run ZXing_ReadBarcodes on a Format_Grayscale8 QImage."""
    width = gray_img.width()
    height = gray_img.height()
    stride = gray_img.bytesPerLine()
    buf_ptr = int(gray_img.constBits())

    iv = None
    opts = None
    barcodes = None
    try:
        iv = lib.ZXing_ImageView_new(
            buf_ptr, width, height, _ZXING_IMAGE_FORMAT_LUM, stride, 1
        )
        if not iv:
            return None

        opts = lib.ZXing_ReaderOptions_new()
        if not opts:
            return None

        lib.ZXing_ReaderOptions_setFormats(opts, _ZXING_QR_FORMATS)
        lib.ZXing_ReaderOptions_setTryHarder(opts, True)
        lib.ZXing_ReaderOptions_setTryRotate(opts, True)
        lib.ZXing_ReaderOptions_setTryInvert(opts, True)
        lib.ZXing_ReaderOptions_setTryDownscale(opts, True)
        lib.ZXing_ReaderOptions_setMaxNumberOfSymbols(opts, 1)

        barcodes = lib.ZXing_ReadBarcodes(iv, opts)
        if not barcodes:
            return None

        count = lib.ZXing_Barcodes_size(barcodes)
        for i in range(count):
            bc = lib.ZXing_Barcodes_at(barcodes, i)
            if bc and lib.ZXing_Barcode_isValid(bc):
                text_ptr = lib.ZXing_Barcode_text(bc)
                if text_ptr:
                    try:
                        raw = ctypes.string_at(text_ptr).decode("utf-8", errors="replace").strip()
                    finally:
                        lib.ZXing_free(text_ptr)
                    if raw:
                        return raw
        return None
    finally:
        if barcodes:
            lib.ZXing_Barcodes_delete(barcodes)
        if opts:
            lib.ZXing_ReaderOptions_delete(opts)
        if iv:
            lib.ZXing_ImageView_delete(iv)


def decode_qr(qimage) -> str | None:
    """Decode the first QR code in a QImage, or return None if none is found.

    Optimized for speed inside background worker threads:
    - Skips tiny images (< 21x21)
    - Downscales large images to <= 800px before scanning
    - Restricts ZXing to QRCode / MicroQRCode only (stops after 1st match)
    - Composites transparent PNGs onto white before grayscale conversion
    """
    if qimage is None or qimage.isNull():
        return None

    w, h = qimage.width(), qimage.height()
    if w < _MIN_QR_DIM or h < _MIN_QR_DIM:
        return None

    lib = _get_zxing_lib()
    if lib is None:
        return None

    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QImage, QPainter

        img = qimage
        if w > _MAX_SCAN_DIM or h > _MAX_SCAN_DIM:
            img = img.scaled(
                _MAX_SCAN_DIM,
                _MAX_SCAN_DIM,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )

        # If image has alpha channel, flatten onto white so transparent QR PNGs decode cleanly
        if img.hasAlphaChannel():
            flat = QImage(img.size(), QImage.Format.Format_RGB32)
            flat.fill(Qt.GlobalColor.white)
            painter = QPainter(flat)
            painter.drawImage(0, 0, img)
            painter.end()
            gray = flat.convertToFormat(QImage.Format.Format_Grayscale8)
        else:
            gray = img.convertToFormat(QImage.Format.Format_Grayscale8)

        if gray.isNull():
            return None

        return _decode_gray_qimage(lib, gray)
    except Exception as e:
        print(f"QR decode error: {e}")
        return None


# ── URL detection & Linux safety filter ──────────────────────────────────────

_DANGEROUS_SCHEMES = frozenset({
    "file", "javascript", "data", "vbscript", "blob",
})

_URL_SCHEME_RE = re.compile(
    r"^(?:https?|ftp|file|javascript|data|vbscript|blob):(?://)?\S+$",
    re.IGNORECASE,
)

_WWW_OR_DOMAIN_RE = re.compile(
    r"^(?:www\.)?(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?::\d{1,5})?(?:/\S*)?$",
    re.IGNORECASE,
)

# Multi-part Linux package/script extensions (checked before single extensions)
_LINUX_COMPOUND_EXTS = (
    ".pkg.tar.zst",
    ".pkg.tar.xz",
    ".pkg.tar.gz",
    ".tar.sh",
    ".bin.sh",
)

# Single-extension Linux executables, installers, and scripts
_LINUX_DANGEROUS_EXTS = frozenset({
    # Shell & scripts
    ".sh", ".bash", ".zsh", ".fish", ".ksh", ".csh",
    ".py", ".pyc", ".pl", ".rb", ".jar", ".lua",
    # Linux executables & desktop entries
    ".run", ".bin", ".elf", ".appimage", ".desktop", ".service", ".so",
    # Linux packages & installers
    ".deb", ".rpm", ".flatpak", ".flatpakref", ".flatpakrepo", ".snap", ".pkg",
})

# Query parameters frequently used for file download endpoints
_DOWNLOAD_QUERY_KEYS = frozenset({
    "file", "filename", "name", "download", "path", "attachment",
    "response-content-disposition", "dl", "target",
})


def is_qr_url(text: str | None) -> bool:
    """Return True if the decoded QR payload is a single URL (or dangerous URI)."""
    if not text:
        return False
    s = str(text).strip()
    if not s or "\n" in s or "\r" in s or any(ch.isspace() for ch in s):
        return False
    if _URL_SCHEME_RE.match(s):
        return True
    if _WWW_OR_DOMAIN_RE.match(s):
        return True
    return False


def normalize_qr_url(text: str) -> str:
    """Ensure web URLs without scheme (e.g. www.example.com) have https://."""
    s = str(text or "").strip()
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", s):
        return s
    return "https://" + s


_STRIP_PREFIX_RE = re.compile(
    r"^(?:https?://|ftp://|file://|javascript:|data:|vbscript:|blob:)+",
    re.IGNORECASE,
)
_URL_TRIGGER_RE = re.compile(r"(?:https?://|ftp://|www\.)", re.IGNORECASE)


def strip_qr_url_prefix(text: str) -> str:
    """Strip URL protocols and www. so a copied QR URL behaves as plain text."""
    s = str(text or "").strip()
    if not is_qr_url(s):
        return s
    cleaned = _STRIP_PREFIX_RE.sub("", s)
    cleaned = _URL_TRIGGER_RE.sub("", cleaned)
    return cleaned.strip() or s


def _match_dangerous_linux_ext(candidate: str) -> str | None:
    """Check if a decoded path or filename ends with a dangerous Linux extension."""
    if not candidate:
        return None
    cleaned = unquote(str(candidate)).strip().rstrip("/\"' );,>")
    lower = cleaned.lower()

    for ext in _LINUX_COMPOUND_EXTS:
        if lower.endswith(ext):
            return ext

    # Extract final filename segment
    basename = lower.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in basename:
        ext = "." + basename.rsplit(".", 1)[-1]
        if ext in _LINUX_DANGEROUS_EXTS:
            return ext
    return None


def check_qr_url_risk(raw_url: str) -> tuple[bool, str | None, str | None]:
    """Analyze a QR URL statically for Linux file/script/scheme risks.

    Returns:
        (is_risky, reason, indicator)
        - reason: 'dangerous_scheme' | 'dangerous_extension' | None
        - indicator: e.g. 'javascript:' or '.sh' / '.appimage' / '.deb'
    """
    if not raw_url:
        return (False, None, None)

    s = str(raw_url).strip()

    # Check scheme before normalization so dangerous schemes are always caught
    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", s)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme in _DANGEROUS_SCHEMES:
            return (True, "dangerous_scheme", f"{scheme}:")

    normalized = normalize_qr_url(s)
    try:
        parsed = urlparse(normalized)
    except Exception:
        return (False, None, None)

    # 1. Check URL path directly (e.g. https://host/install.sh or .../App.AppImage)
    ext = _match_dangerous_linux_ext(parsed.path)
    if ext:
        return (True, "dangerous_extension", ext)

    # 2. Check common download query parameters (e.g. ?filename=setup.deb)
    if parsed.query:
        params = parse_qs(parsed.query, keep_blank_values=False)
        for key, values in params.items():
            k = key.lower()
            if k in _DOWNLOAD_QUERY_KEYS or "file" in k or "disposition" in k:
                for val in values:
                    # Handle Content-Disposition style: attachment; filename="run.sh"
                    decoded_val = unquote(val)
                    fn_match = re.search(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';]+)', decoded_val, re.IGNORECASE)
                    target = fn_match.group(1) if fn_match else decoded_val
                    ext = _match_dangerous_linux_ext(target)
                    if ext:
                        return (True, "dangerous_extension", ext)

    return (False, None, None)
