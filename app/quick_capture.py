"""
quick_capture.py -- 5.1.0: a small, always-available
capture window, opened anywhere in Windows by a global hotkey, that never
opens the galaxy.

This is a SEPARATE PROCESS from server.py, run alongside focus_overlay.py
by jarvis_supervisor.py -- the same reasoning as focus_overlay.py: a
global hotkey and an always-on-top popup both need a real top-level OS
window and OS-level hooks, which a browser tab can never provide. It talks
to server.py purely over HTTP, the same routes the web page already uses
(/remember, /capture/file, /paper/extract, /paper/save) -- no new capture
plumbing, no parallel system.

Pipeline:
    GLOBAL HOTKEY -> SMALL CAPTURE WINDOW -> TYPE / PASTE / DROP -> ENTER -> CAPTURED
  - typed or pasted text  -> POST /remember (mode "paste", so it's kept
    word for word even if it starts with "remember")
  - a file (Browse button, or a drop if the OS hook loads)  -> POST
    /capture/file, the same route the page's file picker uses
  - a pasted clipboard image -> POST /paper/extract (the vision model
    reads it) and the transcription is dropped into the text box for you
    to check/edit -- the same box you'd press Enter on for typed text, so
    the existing "you can correct it before it's saved" rule from the
    paper/photo path still holds. Enter then saves via /paper/save.

WHY THIS CAN'T BE FULLY VERIFIED IN THE DEV SANDBOX (same as
focus_overlay.py): tkinter isn't installed in this Linux dev sandbox, and
RegisterHotKey / the clipboard / DragAcceptFiles are real Win32 calls.
Everything in this file that ISN'T a Tk or ctypes call -- hotkey spec
parsing, submit routing, the HTTP calls -- is written to be tested on its
own (see test_quick_capture.py), and that part IS verified for real. The
window itself, the hotkey firing, and clipboard/drop handling need your
first real run on Windows.
"""

import base64
import ctypes
import json
import os
import queue
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib

ROOT = os.path.dirname(os.path.abspath(__file__))
SERVER_URL = "http://localhost:4700"
CONFIG_PATH = os.path.join(ROOT, "config.json")
IS_WINDOWS = sys.platform == "win32"

DEFAULT_HOTKEY = "ctrl+shift+j"

# ---- pure logic: hotkey spec parsing --------------------------------------

# Win32 MOD_* values (RegisterHotKey), and the VK_* codes we support by name.
MOD_BITS = {"alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004, "win": 0x0008}
_VK_NAMED = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "escape": 0x1B, "esc": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
}
_VK_NAMED.update({f"f{n}": 0x70 + (n - 1) for n in range(1, 13)})  # VK_F1=0x70 .. VK_F12=0x7B


def parse_hotkey(spec):
    """'ctrl+shift+j' -> (modifiers_bitmask, vk_code). Raises ValueError for
    anything unrecognised or with no real key (pure, no OS calls)."""
    if not spec or not isinstance(spec, str):
        raise ValueError("no hotkey given")
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError("a hotkey needs at least one modifier and one key, e.g. ctrl+shift+j")
    *mods, key = parts
    modifiers = 0
    for m in mods:
        if m not in MOD_BITS:
            raise ValueError(f"unknown modifier '{m}' (use alt/ctrl/shift/win)")
        modifiers |= MOD_BITS[m]
    if len(key) == 1 and (key.isalnum()):
        vk = ord(key.upper())
    elif key in _VK_NAMED:
        vk = _VK_NAMED[key]
    else:
        raise ValueError(f"unknown key '{key}'")
    return modifiers, vk


def load_hotkey_spec(config_path=CONFIG_PATH, default=DEFAULT_HOTKEY, key="quick_capture_hotkey"):
    """Reads `key` from config.json (default "quick_capture_hotkey"; 5.4.3
    also uses this for focus_overlay.py's "focus_overlay_hotkey", key=
    that instead -- same file, same convention, no second parser). Never
    raises: a missing file, malformed JSON or an unparseable spec all just
    fall back to the default, so a typo in config.json can never stop
    Jarvis starting."""
    try:
        with open(config_path, encoding="utf-8") as f:
            spec = json.load(f).get(key) or default
    except (OSError, ValueError):
        return default
    try:
        parse_hotkey(spec)
    except ValueError:
        return default
    return spec


def hotkey_label(spec):
    """'ctrl+shift+j' -> 'Ctrl+Shift+J', for display."""
    return "+".join(p.strip().capitalize() for p in spec.split("+") if p.strip())


# ---- pure logic: deciding what a submission is, and its HTTP payload -----

def classify_input(text, image_bytes, file_path):
    """Pure: which capture route a submission should take. Exactly one of
    the three should really be set; file_path wins if a file was staged,
    then an image still being transcribed/edited, then plain text."""
    if file_path:
        return "file"
    if image_bytes:
        return "image"
    if (text or "").strip():
        return "text"
    return "empty"


def remember_payload(text, source="typed"):
    return {"message": text, "source": source, "mode": "paste"}


def post_json(path, payload, server_url=SERVER_URL, timeout=8.0):
    """POST JSON to a server route. Returns (data, error); never raises --
    the capture window has to stay usable and say "can't reach Jarvis"
    rather than crash if the server is down."""
    try:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(f"{server_url}{path}", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return None, str(exc)


def submit_text(text, server_url=SERVER_URL):
    """-> (ok, message)."""
    data, error = post_json("/remember", remember_payload(text), server_url)
    if error:
        return False, f"Can't reach Jarvis: {error}"
    if not data or not data.get("ok"):
        return False, (data or {}).get("error") or "Jarvis couldn't save that."
    if data.get("duplicate"):
        return True, "Already captured a moment ago."
    return True, "Captured."


def submit_file(path, server_url=SERVER_URL, read_bytes=None):
    """-> (ok, message). read_bytes is injectable for tests; defaults to a
    real file read."""
    try:
        data = read_bytes(path) if read_bytes else open(path, "rb").read()
    except OSError as e:
        return False, f"Couldn't read that file: {e}"
    payload = {"filename": os.path.basename(path), "data_base64": base64.b64encode(data).decode("ascii")}
    data, error = post_json("/capture/file", payload, server_url)
    if error:
        return False, f"Can't reach Jarvis: {error}"
    if not data or not data.get("ok"):
        return False, (data or {}).get("spoken") or (data or {}).get("error") or "Jarvis couldn't take that file."
    return True, data.get("spoken") or "Captured."


def extract_image(image_bytes, server_url=SERVER_URL):
    """-> (ok, text_or_message, model_used). Asks the vision model to
    transcribe a pasted image, the same route the page's screenshot paste
    uses. Never saves anything -- the caller puts the result in the text
    box for the user to check, exactly like the existing photo-confirm
    step. model_used is carried through to submit_image so the saved
    record keeps the same model/confidence provenance as the paper path."""
    payload = {"image_base64": base64.b64encode(image_bytes).decode("ascii")}
    data, error = post_json("/paper/extract", payload, server_url)
    if error:
        return False, f"Can't reach Jarvis: {error}", None
    if not data or not data.get("ok"):
        return False, (data or {}).get("error") or "Couldn't read that image.", None
    return True, data.get("text", ""), data.get("model_used")


def submit_image(image_bytes, final_text, server_url=SERVER_URL, extracted_text=None, model_used=None):
    """-> (ok, message). Saves a pasted image with whatever's in the text
    box as the confirmed transcription (the box IS the confirm step).
    extracted_text (the AI's untouched reading, if there was one) is kept
    too, so save_paper can record whether you corrected it -- the same
    provenance the paper/photo path keeps."""
    payload = {"photo_base64": base64.b64encode(image_bytes).decode("ascii"),
               "final_text": final_text, "extracted_text": extracted_text, "model_used": model_used}
    data, error = post_json("/paper/save", payload, server_url)
    if error:
        return False, f"Can't reach Jarvis: {error}"
    if not data or not data.get("ok"):
        return False, (data or {}).get("error") or "Jarvis couldn't save that image."
    return True, data.get("confirmation") or "Captured."


# ---- Win32: clipboard image (registered "PNG" format, or a CF_DIB fallback
# converted to PNG ourselves; ctypes, no Pillow) -----------------------------
# capture.py/inbox.py only accept JPG/PNG/WebP/GIF (checked by signature,
# not by claimed type -- see inbox.image_kind). Some clipboard sources (most
# browsers) put a registered "PNG" format on the clipboard alongside the raw
# bitmap (CF_DIB); we read that directly when it's there. Windows' own
# Snipping Tool, confirmed by live testing, does NOT offer a "PNG" format at
# all -- only CF_BITMAP/CF_DIB/CF_DIBV5 -- which made clipboard capture
# unusable for Jarvis's primary screenshot tool. dib_to_png() below converts
# the CF_DIB payload ourselves for the shapes real screen captures actually
# use (BITMAPINFOHEADER, 32bpp, BI_RGB or BI_BITFIELDS); anything else is
# left unsupported rather than guessed at -- see dib_to_png's docstring.

if IS_WINDOWS:
    import ctypes.wintypes as wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # Explicit signatures throughout: on 64-bit Windows a HANDLE/HWND is
    # 64 bits, and ctypes defaults every untyped arg/return to a 32-bit
    # c_int, which truncates pointers and handles silently rather than
    # raising -- the same reason windows_focus.py declares all of its
    # calls explicitly.
    _user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    _user32.RegisterHotKey.restype = wintypes.BOOL
    _user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wintypes.BOOL
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostThreadMessageW.restype = wintypes.BOOL
    _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    _kernel32.GlobalSize.restype = ctypes.c_size_t
    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    _shell32.DragAcceptFiles.restype = None
    _shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    _shell32.DragQueryFileW.restype = wintypes.UINT
    _shell32.DragFinish.argtypes = [wintypes.HANDLE]
    _shell32.DragFinish.restype = None

    # LRESULT/LONG_PTR are pointer-width (64 bits on 64-bit Windows) --
    # using c_long here (32 bits) would truncate a real window handle or
    # the previous WNDPROC address on any modern (x64) Windows install.
    _LRESULT = ctypes.c_ssize_t
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_void_p
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    _user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    _user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.CallWindowProcW.restype = _LRESULT
    _WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    GWLP_WNDPROC = -4
    WM_DROPFILES = 0x0233
    CF_DIB = 8


def install_drop_hook(hwnd, on_files):
    """
    Best-effort native drag-and-drop for the capture window (
    section 6). Windows-only; never raises -- on any failure this just
    means files still work through the Browse button, which always works
    regardless.

    How it works: DragAcceptFiles marks the window as a drop target, then
    WM_DROPFILES arrives through the window's own message procedure, so
    we replace it (SetWindowLongPtrW, GWLP_WNDPROC) with a small one that
    handles WM_DROPFILES itself and forwards every other message to Tk's
    original procedure via CallWindowProcW -- Tk keeps working normally;
    we only ever intercept the one message type we added.

    Returns the new WNDPROC ctypes callback object, which the caller MUST
    keep a live reference to for as long as the window exists (ctypes
    would otherwise free the function and Windows would call into freed
    memory the next time any message arrives).
    """
    if not IS_WINDOWS:
        return None
    try:
        old_proc = _user32.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)
        if not old_proc:
            return None

        def wndproc(hw, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                try:
                    hdrop = wparam
                    count = _shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                    paths = []
                    for i in range(count):
                        n = _shell32.DragQueryFileW(hdrop, i, None, 0)
                        buf = ctypes.create_unicode_buffer(n + 1)
                        _shell32.DragQueryFileW(hdrop, i, buf, n + 1)
                        paths.append(buf.value)
                    on_files(paths)
                finally:
                    _shell32.DragFinish(wparam)
                return 0
            return _user32.CallWindowProcW(old_proc, hw, msg, wparam, lparam)

        new_proc = _WNDPROC(wndproc)
        if not _user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(new_proc, ctypes.c_void_p)):
            return None
        _shell32.DragAcceptFiles(hwnd, True)
        return new_proc
    except Exception:
        return None


def _byte_aligned_shift(mask):
    """A channel mask is only usable here if it's exactly one whole byte
    (0xFF) sitting at a byte boundary -- the ordinary case for every real
    32bpp screen capture. Anything else (a 5-6-5 mask, overlapping masks,
    a mask that isn't 8 bits wide) returns None so the caller can refuse
    rather than guess at the scaling."""
    for shift in (0, 8, 16, 24):
        if mask == (0xFF << shift):
            return shift
    return None


def _png_chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _encode_png(rgb_scanlines, width, height):
    """rgb_scanlines: top-down, one PNG filter-type byte (0) then width*3
    RGB bytes per row, already concatenated. -> PNG bytes (8-bit RGB,
    colour type 2, no interlace, no palette, no alpha -- see dib_to_png)."""
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rgb_scanlines), 9)
    return signature + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def dib_to_png(dib_data):
    """Converts a CF_DIB clipboard payload (a BITMAPINFOHEADER followed by
    pixel data, exactly what GetClipboardData(CF_DIB) hands back) into a
    real PNG, using only struct/zlib -- no Pillow, no other dependency.

    Pure function (no ctypes, no Windows calls) so it's testable anywhere,
    including this project's non-Windows dev sandbox.

    Handles exactly what real screen-capture tools produce -- confirmed by
    live-testing Windows' own Snipping Tool, which offers no "PNG"
    clipboard format at all, only CF_DIB/CF_DIBV5 as a 32bpp, BI_BITFIELDS,
    bottom-up bitmap:
      - the classic BITMAPINFOHEADER (biSize == 40) only -- not the newer
        BITMAPV4/V5HEADER variants, which carry other fields at the same
        offset and would be silently misread as something else;
      - 32 bits per pixel;
      - BI_RGB (compression 0, the conventional 0x00RRGGBB layout) or
        BI_BITFIELDS (compression 3, three channel masks immediately after
        the header -- what Snipping Tool actually sends);
      - byte-aligned channel masks (see _byte_aligned_shift);
      - both bottom-up (the normal case: a positive biHeight) and top-down
        (a negative biHeight) row order;
      - the standard 4-byte row padding via the real DIB row-size formula,
        not an assumption that rows are tightly packed.
    Anything outside that -- a paletted or RLE-compressed DIB, a bit depth
    other than 32, non-byte-aligned masks, a header or pixel buffer too
    short for its own declared size -- returns None. Quick capture then
    tells you honestly that it can't read the picture, rather than
    reinterpreting bytes it isn't sure about.

    No alpha channel is ever emitted: a plain BITMAPINFOHEADER (unlike
    BITMAPV4HEADER onward) has no alpha-mask field, and the 4th byte of a
    32bpp screen-capture pixel is unused padding, not real transparency --
    treating it as alpha would tint or hollow out the image."""
    try:
        if len(dib_data) < 40:
            return None
        (hdr_size, width, height, _planes, bpp, compression, _img_size,
         _xppm, _yppm, _clr_used, _clr_important) = struct.unpack("<IiiHHIIiiII", dib_data[:40])
        if hdr_size != 40 or bpp != 32:
            return None

        if compression == 0:
            r_mask, g_mask, b_mask = 0x00FF0000, 0x0000FF00, 0x000000FF
            pixel_offset = 40
        elif compression == 3:
            if len(dib_data) < 52:
                return None
            r_mask, g_mask, b_mask = struct.unpack("<III", dib_data[40:52])
            pixel_offset = 52
        else:
            return None

        shifts = [_byte_aligned_shift(m) for m in (r_mask, g_mask, b_mask)]
        if any(s is None for s in shifts):
            return None
        r_shift, g_shift, b_shift = shifts

        top_down = height < 0
        height = abs(height)
        if width <= 0 or height == 0:
            return None

        row_size = ((width * bpp + 31) // 32) * 4     # the real DIB row-padding formula
        needed = row_size * height
        pixels = dib_data[pixel_offset:pixel_offset + needed]
        if len(pixels) < needed:
            return None

        raw = bytearray()
        for y in range(height):
            src_row = y if top_down else (height - 1 - y)
            row = pixels[src_row * row_size: src_row * row_size + width * 4]
            raw.append(0)              # PNG filter type 0 (None) for this scanline
            for x in range(width):
                px = int.from_bytes(row[x * 4:x * 4 + 4], "little")
                raw.append((px >> r_shift) & 0xFF)
                raw.append((px >> g_shift) & 0xFF)
                raw.append((px >> b_shift) & 0xFF)

        return _encode_png(raw, width, height)
    except (struct.error, ValueError, OverflowError):
        return None


def _read_clipboard_handle(fmt):
    """The clipboard must already be open. -> bytes or None; never raises
    on its own (callers wrap Win32 calls in the same try/except the rest
    of this file uses)."""
    if not fmt:
        return None
    handle = _user32.GetClipboardData(fmt)
    if not handle:
        return None
    size = _kernel32.GlobalSize(handle)
    ptr = _kernel32.GlobalLock(handle)
    if not ptr or not size:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        _kernel32.GlobalUnlock(handle)


def read_clipboard_png():
    """-> PNG bytes or None. Windows-only; never raises. Tries the
    registered "PNG" clipboard format first (unchanged from before); if
    that's not there, falls back to converting CF_DIB ourselves (see
    dib_to_png) -- the only format Snipping Tool actually offers. Returns
    None if neither is present, or if a CF_DIB is present but not in a
    shape dib_to_png supports."""
    if not IS_WINDOWS:
        return None
    try:
        if not _user32.OpenClipboard(None):
            return None
        try:
            fmt = _user32.RegisterClipboardFormatW("PNG")
            data = _read_clipboard_handle(fmt)
            if data:
                return data
            dib_data = _read_clipboard_handle(CF_DIB)
            if dib_data:
                return dib_to_png(dib_data)
            return None
        finally:
            _user32.CloseClipboard()
    except Exception:
        return None


def clipboard_has_unreadable_image():
    """-> True if the clipboard holds SOME image (CF_DIB/CF_BITMAP) that
    read_clipboard_png() couldn't turn into a PNG -- used only to give
    on_paste() an honest message instead of silently doing nothing.
    Windows-only; never raises; returns False (nothing to explain) on any
    doubt, including off Windows."""
    if not IS_WINDOWS:
        return False
    try:
        if not _user32.OpenClipboard(None):
            return False
        try:
            has_bitmap_family = bool(_user32.GetClipboardData(CF_DIB)) or bool(_user32.GetClipboardData(2))  # CF_BITMAP
        finally:
            _user32.CloseClipboard()
        return has_bitmap_family
    except Exception:
        return False


# ---- Win32: global hotkey listener (its own thread, its own message queue) -

class HotkeyListener:
    """Registers a global hotkey with RegisterHotKey(hwnd=None, ...), which
    posts WM_HOTKEY to the calling thread's own message queue rather than
    to a window -- so this needs no window handle, just a thread pumping
    GetMessage. Runs until stop() is called. Puts a sentinel on `fired`
    (a queue.Queue) each time the hotkey is pressed; the Tk main thread
    polls that queue on its own timer, so no Tk call is ever made from
    this thread (Tkinter is not thread-safe)."""

    HOTKEY_ID = 1
    WM_HOTKEY = 0x0312
    WM_QUIT = 0x0012

    def __init__(self, spec, fired_queue):
        self.spec = spec
        self.fired = fired_queue
        self._thread_id = None
        self._thread = None
        self._registered = False
        self.error = None

    def start(self):
        if not IS_WINDOWS:
            self.error = "the global hotkey is Windows-only"
            return False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        for _ in range(50):          # up to ~1s for the thread to register
            if self._registered or self.error:
                break
            time.sleep(0.02)
        return self._registered

    def _run(self):
        self._thread_id = _kernel32.GetCurrentThreadId()
        try:
            modifiers, vk = parse_hotkey(self.spec)
        except ValueError as e:
            self.error = str(e)
            return
        if not _user32.RegisterHotKey(None, self.HOTKEY_ID, modifiers, vk):
            self.error = f"couldn't register {self.spec} (another app may already use it)"
            return
        self._registered = True
        try:
            msg = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == self.WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    self.fired.put(True)
        finally:
            _user32.UnregisterHotKey(None, self.HOTKEY_ID)

    def stop(self):
        if IS_WINDOWS and self._thread_id:
            _user32.PostThreadMessageW(self._thread_id, self.WM_QUIT, 0, 0)


# ---- Tk window: only imported/built when this file is actually run -------

def run():
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError:
        print(
            "tkinter isn't available in this Python install.\n"
            "On Windows, reinstalling Python from python.org with the "
            "default options includes it -- no separate pip install needed."
        )
        sys.exit(1)

    spec = load_hotkey_spec()
    label = hotkey_label(spec)
    fired = queue.Queue()
    listener = HotkeyListener(spec, fired)
    listener.start()

    T = {"bg": "#0d1320", "bar": "#16213a", "border": "#3aa7c9", "text": "#eef4ff",
         "muted": "#9fb0cc", "button": "#22314f", "danger": "#ff6b6b", "ok": "#3ddc84"}

    root = tk.Tk()
    root.title("Jarvis Quick Capture")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg=T["border"])
    w, h = 460, 170
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 3}")

    state = {"file_path": None, "image_bytes": None, "extracted_text": None, "model_used": None, "busy": False}

    inner = tk.Frame(root, bg=T["bg"])
    inner.pack(fill="both", expand=True, padx=1, pady=1)
    bar = tk.Frame(inner, bg=T["bar"], height=24)
    bar.pack(fill="x")
    tk.Label(bar, text=f"JARVIS QUICK CAPTURE  ({label})", font=("Segoe UI", 8, "bold"),
             fg=T["muted"], bg=T["bar"]).pack(side="left", padx=8, pady=3)

    status = tk.Label(inner, text="Type, paste, or Browse a file. Enter to capture, Esc to dismiss.",
                       font=("Segoe UI", 8), fg=T["muted"], bg=T["bg"], anchor="w")
    status.pack(fill="x", padx=8, pady=(6, 2))

    text = tk.Text(inner, height=4, font=("Segoe UI", 11), fg=T["text"], bg="#131c2e",
                   insertbackground=T["text"], relief="flat", wrap="word")
    text.pack(fill="both", expand=True, padx=8, pady=(0, 6))

    controls = tk.Frame(inner, bg=T["bg"])
    controls.pack(fill="x", padx=8, pady=(0, 8))
    file_label = tk.Label(controls, text="", font=("Segoe UI", 8), fg=T["muted"], bg=T["bg"])
    file_label.pack(side="left")

    def set_status(msg, color=None):
        status.config(text=msg, fg=color or T["muted"])

    def clear_state():
        state["file_path"] = None
        state["image_bytes"] = None
        state["extracted_text"] = None
        state["model_used"] = None
        file_label.config(text="")
        text.delete("1.0", "end")
        set_status("Type, paste, or Browse a file. Enter to capture, Esc to dismiss.")

    def show_window():
        clear_state()
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        text.focus_force()

    def hide_window():
        root.withdraw()

    def stage_file(path):
        state["file_path"] = path
        state["image_bytes"] = None
        file_label.config(text=f"File staged: {os.path.basename(path)}")
        set_status("Press Enter to send this file, or Esc to clear it.")

    def browse_file():
        path = filedialog.askopenfilename(parent=root, title="Capture a file")
        if path:
            stage_file(path)

    def on_files_dropped(paths):
        """Called from install_drop_hook's WNDPROC -- Tk's own message
        loop delivers WM_DROPFILES on the same (main) thread root.mainloop()
        runs on, so this can touch widgets directly, unlike the hotkey
        thread's callback. Only the first dropped file is used (
        section 6 is one file at a time, same as the page's file picker)."""
        if not root.winfo_viewable():
            show_window()
        if paths:
            stage_file(paths[0])

    tk.Button(controls, text="Browse…", command=browse_file, font=("Segoe UI", 8),
             fg=T["text"], bg=T["button"], relief="flat", padx=8).pack(side="right")

    def on_paste(_event=None):
        """Ctrl+V: an image on the clipboard wins over plain text -- text
        already pastes itself via Tk's normal handling, so this only acts
        when there's a readable image (a "PNG" clipboard format, or a
        CF_DIB read_clipboard_png() could convert) and no text is likely
        wanted. If there's an image but it couldn't be read (an unsupported
        DIB shape), that's said out loud rather than doing nothing, so a
        failed paste doesn't look identical to no paste at all."""
        png = read_clipboard_png()
        if png and not state["file_path"]:
            state["image_bytes"] = png
            text.delete("1.0", "end")
            text.insert("1.0", "[image pasted -- reading it now…]")
            set_status("Reading the image…")

            def go():
                ok, result, model_used = extract_image(png)
                def apply():
                    if state["image_bytes"] is not png:
                        return   # a newer paste/clear happened meanwhile
                    if ok:
                        state["extracted_text"] = result
                        state["model_used"] = model_used
                        text.delete("1.0", "end")
                        text.insert("1.0", result)
                        set_status("Check the text, then press Enter to save it with the picture.")
                    else:
                        # Unstage the image rather than leaving the
                        # placeholder text as something Enter could save.
                        state["image_bytes"] = None
                        text.delete("1.0", "end")
                        set_status(result, T["danger"])
                root.after(0, apply)
            threading.Thread(target=go, daemon=True).start()
            return "break"
        if not png and not state["file_path"] and clipboard_has_unreadable_image():
            set_status("That picture isn't in a format I can read -- save it as a file and use Browse instead.",
                       T["danger"])
            return "break"
        return None

    def do_submit(_event=None):
        if state["busy"]:
            return "break"
        content = text.get("1.0", "end")
        kind = classify_input(content, state["image_bytes"], state["file_path"])
        if kind == "empty":
            return "break"
        state["busy"] = True
        set_status("Sending…")

        def go():
            if kind == "file":
                ok, msg = submit_file(state["file_path"])
            elif kind == "image":
                ok, msg = submit_image(state["image_bytes"], content.strip(),
                                       extracted_text=state["extracted_text"], model_used=state["model_used"])
            else:
                ok, msg = submit_text(content)

            def apply():
                state["busy"] = False
                if ok:
                    hide_window()
                else:
                    set_status(msg, T["danger"])
            root.after(0, apply)
        threading.Thread(target=go, daemon=True).start()
        return "break"

    def on_escape(_event=None):
        hide_window()
        return "break"

    text.bind("<Control-v>", on_paste)
    text.bind("<Return>", do_submit)
    text.bind("<Escape>", on_escape)
    root.bind("<Escape>", on_escape)

    # Best-effort native drag-and-drop; the Browse button above always
    # works regardless of whether this hook installs successfully. The
    # returned callback object must be kept alive for the window's whole
    # life (see install_drop_hook's docstring), hence the attribute below.
    root._drop_hook = install_drop_hook(root.winfo_id(), on_files_dropped)
    if root._drop_hook is None and IS_WINDOWS:
        print("[quick_capture] native drag-and-drop unavailable; use the Browse button")

    root.withdraw()

    def poll_hotkey():
        try:
            while True:
                fired.get_nowait()
                show_window()
        except queue.Empty:
            pass
        root.after(150, poll_hotkey)

    if listener.error:
        print(f"[quick_capture] hotkey unavailable: {listener.error}")
    poll_hotkey()
    root.mainloop()
    listener.stop()


if __name__ == "__main__":
    run()
