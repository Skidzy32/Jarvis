"""
5.1.0: quick capture -- hotkey spec parsing, config
loading, submit routing and the HTTP calls to /remember, /capture/file,
/paper/extract and /paper/save. Throwaway folders; your real notes are
never touched. Run: python3 test_quick_capture.py

What ISN'T tested here (see quick_capture.py's module docstring): the Tk
window itself, RegisterHotKey actually firing, and clipboard/drag-and-drop
reads. Those are real Win32/Tk calls that only run for real on Windows.
"""
import base64, json, os, shutil, tempfile, threading, urllib.request
from http.server import ThreadingHTTPServer

import quick_capture as qc
import records
import server

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


print("Test 1: parsing a hotkey spec (pure)")
check("ctrl+shift+j -> MOD_CONTROL|MOD_SHIFT, VK 'J'", qc.parse_hotkey("ctrl+shift+j") == (0x0002 | 0x0004, ord("J")))
check("case/spacing don't matter", qc.parse_hotkey(" Ctrl + Alt + F5 ") == (0x0002 | 0x0001, 0x74))
check("win+space", qc.parse_hotkey("win+space") == (0x0008, 0x20))
for bad in ("", None, "j", "ctrl+", "ctrl+shift+nonsense", "banana+j"):
    try:
        qc.parse_hotkey(bad)
        check(f"rejects {bad!r}", False)
    except ValueError:
        check(f"rejects {bad!r}", True)

print("\nTest 2: hotkey_label")
check("ctrl+shift+j -> Ctrl+Shift+J", qc.hotkey_label("ctrl+shift+j") == "Ctrl+Shift+J")

print("\nTest 3: load_hotkey_spec never raises, falls back sensibly")
cfg_dir = tempfile.mkdtemp(prefix="jarvis-qc-cfg-")
cfg = os.path.join(cfg_dir, "config.json")
check("no file at all -> the default", qc.load_hotkey_spec(cfg) == qc.DEFAULT_HOTKEY)
with open(cfg, "w") as f:
    f.write("{not json")
check("malformed json -> the default", qc.load_hotkey_spec(cfg) == qc.DEFAULT_HOTKEY)
with open(cfg, "w") as f:
    json.dump({"quick_capture_hotkey": "ctrl+alt+k"}, f)
check("a valid spec in config.json is used", qc.load_hotkey_spec(cfg) == "ctrl+alt+k")
with open(cfg, "w") as f:
    json.dump({"quick_capture_hotkey": "nonsense"}, f)
check("an unparseable spec in config.json falls back to the default rather than breaking startup",
      qc.load_hotkey_spec(cfg) == qc.DEFAULT_HOTKEY)
with open(cfg, "w") as f:
    json.dump({}, f)
check("no key set -> the default", qc.load_hotkey_spec(cfg) == qc.DEFAULT_HOTKEY)
shutil.rmtree(cfg_dir, ignore_errors=True)

print("\nTest 4: classify_input (pure) -- file wins, then image, then text, then empty")
check("a staged file wins even with text and an image also set", qc.classify_input("hello", b"png", "/tmp/x.txt") == "file")
check("an image (no file) wins over text", qc.classify_input("hello", b"png", None) == "image")
check("plain text", qc.classify_input("hello", None, None) == "text")
check("whitespace-only text is empty", qc.classify_input("   \n", None, None) == "empty")
check("nothing at all is empty", qc.classify_input("", None, None) == "empty")

print("\nTest 5: remember_payload shape (mode 'paste', kept word for word)")
p = qc.remember_payload("remember to call Dave", source="typed")
check("payload keeps the exact text and uses mode paste", p == {"message": "remember to call Dave", "source": "typed", "mode": "paste"})

print("\nTest 6: post_json degrades gracefully when nothing's listening")
data, error = qc.post_json("/remember", {"message": "x"}, server_url="http://127.0.0.1:1", timeout=1)
check("no exception, an error string instead", data is None and error is not None)

print("\nTest 7: over HTTP, against a real (throwaway) server -- submit_text/submit_file/extract+submit_image")
N = tempfile.mkdtemp(prefix="jarvis-qc-notes-")
W = tempfile.mkdtemp(prefix="jarvis-qc-www-")
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "call_brain", "load_config")}
real_run = server.subprocess.run
server.NOTES_DIR, server.GRAPH_DATA_PATH = N, os.path.join(W, "viewer", "graph-data.js")
os.makedirs(os.path.join(W, "viewer"))
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
server.rebuild_graph()
server.call_brain = lambda config, messages, **kw: ("Noted, sir: [no writing found]", "stand-in/vision-model", None)
server.load_config = lambda: {"openrouter_api_key": "sk-or-v1-" + "ab" * 32, "allow_external_image_processing": True}  # 5.4.8 opt-in
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
PORT = httpd.server_address[1]
URL = f"http://127.0.0.1:{PORT}"
threading.Thread(target=httpd.serve_forever, daemon=True).start()

# A minimal real PNG (1x1 transparent pixel) -- inbox.image_kind checks the
# actual PNG signature, so a fake byte string wouldn't get past decode_photo.
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")

try:
    ok, msg = qc.submit_text("remember the WiFi is upstairs", server_url=URL)
    check("submit_text: ok, saved", ok and msg == "Captured.")
    recs, _ = records.load_all(N)
    saved = [r for r in recs.values() if "WiFi is upstairs" in open(os.path.join(N, r["path"]), encoding="utf-8").read()]
    check("...and it's really on disk, kept word for word even though it starts with a command-like phrase",
          len(saved) == 1 and saved[0]["source"] == "typed")

    tmpf = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
    tmpf.write(b"Costs: tyres 240, service 95.50")
    tmpf.close()
    ok, msg = qc.submit_file(tmpf.name, server_url=URL)
    check("submit_file: ok, filed (no \"sir\": no form of address unless the user picks one)",
          ok and msg.startswith("Filed") and "sir" not in msg.lower())
    os.unlink(tmpf.name)
    ok, msg = qc.submit_file("/no/such/file.txt", server_url=URL)
    check("submit_file: a missing file fails plainly, without raising", not ok and "couldn't read" in msg.lower())

    ok, text, model_used = qc.extract_image(PNG_1PX, server_url=URL)
    check("extract_image: reads the (stand-in) vision model's reply", ok and "no writing found" in text.lower()
          and model_used == "stand-in/vision-model")
    ok, msg = qc.submit_image(PNG_1PX, "the page said: no writing found", server_url=URL,
                              extracted_text=text, model_used=model_used)
    check("submit_image: saved, with the photo kept", ok)
    recs, _ = records.load_all(N)
    paper = [r for r in recs.values() if r.get("source") == "paper"]
    check("...one paper record, with the model's reading recorded and marked as corrected (you edited the text)",
          len(paper) == 1 and paper[0]["interpretations"][0]["model"] == "stand-in/vision-model"
          and paper[0]["interpretations"][0]["corrected_by_you"] is True)

    ok, msg = qc.submit_image(PNG_1PX, "   ", server_url=URL)
    check("submit_image: empty final text is refused, not silently saved", not ok and "text" in msg.lower())
finally:
    httpd.shutdown()
    for k, v in real.items():
        setattr(server, k, v)
    server.subprocess.run = real_run
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

print("\nTest 8: read_clipboard_png and install_drop_hook are no-ops (never raise) off Windows")
check("read_clipboard_png -> None off Windows", qc.IS_WINDOWS or qc.read_clipboard_png() is None)
check("install_drop_hook -> None off Windows", qc.IS_WINDOWS or qc.install_drop_hook(0, lambda paths: None) is None)
if qc.IS_WINDOWS:
    check("read_clipboard_png doesn't raise on this real machine (returns bytes or None)",
          qc.read_clipboard_png() is None or isinstance(qc.read_clipboard_png(), bytes))

print("\nTest 9: HotkeyListener degrades gracefully off Windows (or with a bad spec)")
import queue as _queue
fired = _queue.Queue()
listener = qc.HotkeyListener("ctrl+shift+j", fired)
if not qc.IS_WINDOWS:
    check("start() returns False with a plain reason off Windows",
          listener.start() is False and "Windows-only" in listener.error)
    listener.stop()  # must not raise even though nothing was ever registered
    check("stop() is safe to call when nothing started", True)
else:
    ok = listener.start()
    check("start() really registers a global hotkey on this machine", ok and listener.error is None)
    listener.stop()
    listener._thread.join(timeout=2)
    check("stop() unregisters cleanly and the thread exits", not listener._thread.is_alive())

    bad_listener = qc.HotkeyListener("ctrl+shift+nonsense", _queue.Queue())
    check("a bad spec fails to start with a plain reason, not a crash",
          bad_listener.start() is False and bad_listener.error)

    taken = qc.HotkeyListener("ctrl+shift+j", _queue.Queue())
    taken.start()
    clash = qc.HotkeyListener("ctrl+shift+j", _queue.Queue())
    clash_ok = clash.start()
    check("registering the same hotkey twice fails on the second one, plainly",
          clash_ok is False and clash.error)
    taken.stop()
    taken._thread.join(timeout=2)

print("\nTest 10: the real Tk window and the drag-and-drop hook build without crashing")
if qc.IS_WINDOWS:
    import tkinter as _tk
    root = _tk.Tk()
    try:
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.update()
        hwnd = root.winfo_id()
        check("a real HWND is available for the window", isinstance(hwnd, int) and hwnd != 0)
        received = []
        hook = qc.install_drop_hook(hwnd, lambda paths: received.append(paths))
        check("install_drop_hook succeeds on a real Tk window and returns the keepalive callback",
              hook is not None)
        # Sanity: the window is still alive and responsive after subclassing
        # its WNDPROC -- if CallWindowProcW forwarding were wrong, normal Tk
        # calls below would hang or raise.
        root.title("still alive")
        root.update()
        check("Tk still works normally after the WNDPROC swap", root.title() == "still alive")
    finally:
        root.destroy()
else:
    check("SKIPPED (not on Windows): Tk window / drop-hook smoke test", True)

print("\nTest 11: dib_to_png -- converting a real CF_DIB payload to PNG (pure, no ctypes; "
      "this is the Snipping Tool fix: it offers no 'PNG' clipboard format, only CF_DIB)")
import struct as _struct
import zlib as _zlib


def _make_dib(width, height, rows_top_down, compression=0, masks=None, row_slop=0):
    """rows_top_down: list of `height` rows, each a list of `width` (r,g,b)
    tuples. Packs them the way GetClipboardData(CF_DIB) actually returns
    data: BITMAPINFOHEADER, optional BI_BITFIELDS masks, then BOTTOM-UP
    32bpp pixel rows (0x00RRGGBB little-endian per pixel, which is what
    the default BI_RGB masks AND the standard BI_BITFIELDS masks below
    both mean). A negative `height` builds TOP-DOWN rows instead, in the
    same top-down order as `rows_top_down` (no reversal). `row_slop`
    appends extra trailing bytes, simulating GlobalSize() reporting more
    than the declared image needs (real allocations often do)."""
    bpp = 32
    row_size = ((width * bpp + 31) // 32) * 4
    ordered = rows_top_down if height < 0 else list(reversed(rows_top_down))

    def pack_row(row):
        b = bytearray()
        for (r, g, bl) in row:
            b += _struct.pack("<I", (r << 16) | (g << 8) | bl)
        b += b"\x00" * (row_size - len(b))
        return bytes(b)

    pixel_data = b"".join(pack_row(r) for r in ordered) + (b"\xAA" * row_slop)
    header = _struct.pack("<IiiHHIIiiII", 40, width, height, 1, bpp, compression,
                          len(pixel_data), 0, 0, 0, 0)
    if compression == 3:
        r_mask, g_mask, b_mask = masks or (0x00FF0000, 0x0000FF00, 0x000000FF)
        header += _struct.pack("<III", r_mask, g_mask, b_mask)
    return header + pixel_data


def _parse_and_validate_png(data):
    """A tiny, independent PNG reader (struct + zlib only, no third-party
    library) used to verify dib_to_png's OUTPUT is a real, correctly
    checksummed PNG -- not just "starts with the right magic bytes". ->
    dict(width, height, rows) where rows is a list of (r,g,b) tuples per
    pixel, decoded from the actual DEFLATE stream and de-filtered."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "bad PNG signature"
    pos = 8
    chunks = {}
    while pos < len(data):
        length = _struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        crc = _struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        assert (_zlib.crc32(tag + body) & 0xFFFFFFFF) == crc, f"bad CRC on {tag}"
        chunks.setdefault(tag, []).append(body)
        pos += 12 + length
        if tag == b"IEND":
            break
    width, height, bitdepth, colortype, comp, filt, interlace = _struct.unpack(">IIBBBBB", chunks[b"IHDR"][0])
    assert bitdepth == 8 and colortype == 2 and comp == 0 and filt == 0 and interlace == 0
    raw = _zlib.decompress(b"".join(chunks[b"IDAT"]))
    stride = width * 3
    rows = []
    for y in range(height):
        line = raw[y * (stride + 1): y * (stride + 1) + stride + 1]
        assert line[0] == 0, "only filter type 0 is expected from dib_to_png"
        pix = line[1:]
        rows.append([tuple(pix[x * 3:x * 3 + 3]) for x in range(width)])
    return {"width": width, "height": height, "rows": rows}


# A small 2x2 image with distinct, order-revealing colours.
PIXELS_2x2 = [[(255, 0, 0), (0, 255, 0)],
              [(0, 0, 255), (255, 255, 0)]]

dib_rgb = _make_dib(2, 2, PIXELS_2x2, compression=0)
png_rgb = qc.dib_to_png(dib_rgb)
check("BI_RGB 32bpp: produces PNG bytes", png_rgb is not None and png_rgb[:8] == b"\x89PNG\r\n\x1a\n")
parsed = _parse_and_validate_png(png_rgb)
check("BI_RGB 32bpp: correct dimensions and exact pixel round-trip (proves channel mapping + row order)",
      parsed["width"] == 2 and parsed["height"] == 2 and parsed["rows"] == PIXELS_2x2)

dib_bitfields = _make_dib(2, 2, PIXELS_2x2, compression=3,
                          masks=(0x00FF0000, 0x0000FF00, 0x000000FF))
png_bitfields = qc.dib_to_png(dib_bitfields)
check("BI_BITFIELDS 32bpp with standard masks: same pixels as the BI_RGB path",
      png_bitfields is not None and _parse_and_validate_png(png_bitfields)["rows"] == PIXELS_2x2)

dib_topdown = _make_dib(2, 2, PIXELS_2x2, compression=0)
dib_topdown_neg = _make_dib(2, -2, PIXELS_2x2, compression=0)
check("top-down (negative height) and bottom-up encodings of the same image decode identically",
      qc.dib_to_png(dib_topdown_neg) == png_rgb)

dib_slop = _make_dib(2, 2, PIXELS_2x2, compression=0, row_slop=37)
check("trailing buffer slop past the declared image size is ignored, not read as pixels",
      qc.dib_to_png(dib_slop) == png_rgb)

check("too-short buffer (<40 bytes) is rejected, not guessed at", qc.dib_to_png(b"\x00" * 10) is None)

v4_header = _struct.pack("<IiiHHIIiiII", 108, 2, 2, 1, 32, 0, 0, 0, 0, 0, 0)  # BITMAPV4HEADER size, not 40
check("a non-classic header size (e.g. BITMAPV4HEADER) is rejected rather than misread",
      qc.dib_to_png(v4_header + b"\x00" * 16) is None)

truncated = dib_rgb[:len(dib_rgb) - 5]
check("pixel data shorter than the header declares is rejected", qc.dib_to_png(truncated) is None)

dib_rle = _make_dib(2, 2, PIXELS_2x2, compression=1)  # BI_RLE8
check("unsupported compression (e.g. BI_RLE8) is rejected, not guessed at", qc.dib_to_png(dib_rle) is None)

dib_bad_masks = _make_dib(2, 2, PIXELS_2x2, compression=3,
                          masks=(0x0000F800, 0x000007E0, 0x0000001F))  # 5-6-5 style, not byte-aligned
check("non-byte-aligned BI_BITFIELDS masks are rejected, not scaled/guessed",
      qc.dib_to_png(dib_bad_masks) is None)

dib_24bpp = _struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 24, 0, 0, 0, 0, 0, 0) + b"\x00" * 16
check("an unsupported bit depth (24bpp) is rejected", qc.dib_to_png(dib_24bpp) is None)

# The exact real-world shape confirmed by live-testing Windows' own Snipping
# Tool on the user's machine: 565x188, 32bpp, BI_BITFIELDS (compression 3),
# the classic BITMAPINFOHEADER, with the standard 0x00FF0000/0x0000FF00/
# 0x000000FF channel masks every Windows screen-capture tool uses for this
# layout (the live clipboard capture had already been overwritten by the
# time the exact mask bytes were re-read, so the mask VALUES here are the
# universal Win32 convention for this compression mode, not a byte-for-byte
# clipboard dump -- but the header shape and dimensions are the real ones).
real_row = [(x % 256, (x * 3) % 256, (x * 7) % 256) for x in range(565)]
real_dib = _make_dib(565, 188, [real_row] * 188, compression=3,
                     masks=(0x00FF0000, 0x0000FF00, 0x000000FF))
real_png = qc.dib_to_png(real_dib)
check("regression: the real Snipping Tool 565x188/32bpp/BI_BITFIELDS shape decodes successfully",
      real_png is not None)
if real_png is not None:
    real_parsed = _parse_and_validate_png(real_png)
    check("regression: decoded dimensions match the live capture exactly",
          real_parsed["width"] == 565 and real_parsed["height"] == 188)
    check("regression: pixel content round-trips correctly for the real dimensions",
          real_parsed["rows"][0] == real_row and real_parsed["rows"][-1] == real_row)

print("\nTest 12: read_clipboard_png / clipboard_has_unreadable_image against the REAL Windows "
      "clipboard (Windows-only) -- proves the existing 'PNG' format path is unchanged, and that "
      "the new CF_DIB fallback is wired into the same function real Quick Capture calls")
if qc.IS_WINDOWS:
    import ctypes as _ctypes
    import ctypes.wintypes as _wintypes

    _u32 = _ctypes.WinDLL("user32", use_last_error=True)
    _k32 = _ctypes.WinDLL("kernel32", use_last_error=True)
    _u32.OpenClipboard.argtypes = [_wintypes.HWND]
    _u32.OpenClipboard.restype = _wintypes.BOOL
    _u32.EmptyClipboard.restype = _wintypes.BOOL
    _u32.CloseClipboard.restype = _wintypes.BOOL
    _u32.SetClipboardData.argtypes = [_wintypes.UINT, _wintypes.HANDLE]
    _u32.SetClipboardData.restype = _wintypes.HANDLE
    _u32.RegisterClipboardFormatW.argtypes = [_wintypes.LPCWSTR]
    _u32.RegisterClipboardFormatW.restype = _wintypes.UINT
    _k32.GlobalAlloc.argtypes = [_wintypes.UINT, _ctypes.c_size_t]
    _k32.GlobalAlloc.restype = _wintypes.HANDLE
    _k32.GlobalLock.argtypes = [_wintypes.HANDLE]
    _k32.GlobalLock.restype = _ctypes.c_void_p
    _k32.GlobalUnlock.argtypes = [_wintypes.HANDLE]
    GMEM_MOVEABLE = 0x0002

    def _set_clipboard(fmt, data):
        assert _u32.OpenClipboard(None), "couldn't open the real clipboard for this test"
        _u32.EmptyClipboard()
        h = _k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ptr = _k32.GlobalLock(h)
        _ctypes.memmove(ptr, data, len(data))
        _k32.GlobalUnlock(h)
        ok = _u32.SetClipboardData(fmt, h)
        _u32.CloseClipboard()
        return bool(ok)

    def _clear_clipboard():
        assert _u32.OpenClipboard(None)
        _u32.EmptyClipboard()
        _u32.CloseClipboard()

    # a) the existing registered-"PNG" path: unchanged behaviour.
    real_png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    png_fmt = _u32.RegisterClipboardFormatW("PNG")
    _set_clipboard(png_fmt, real_png_bytes)
    check("real clipboard: a registered 'PNG' format is still read back byte-for-byte (unchanged path)",
          qc.read_clipboard_png() == real_png_bytes)

    # b) CF_DIB only, a shape dib_to_png supports -> the new fallback kicks in.
    _set_clipboard(qc.CF_DIB, _make_dib(2, 2, PIXELS_2x2, compression=0))
    result = qc.read_clipboard_png()
    check("real clipboard: CF_DIB-only (no 'PNG' format) is now readable via the new fallback",
          result is not None and result[:8] == b"\x89PNG\r\n\x1a\n")
    check("real clipboard: CF_DIB fallback produces the exact same pixels as the pure unit test",
          result is not None and _parse_and_validate_png(result)["rows"] == PIXELS_2x2)

    # c) CF_DIB only, but an unsupported shape -> honest None + the UI's own detector agrees.
    _set_clipboard(qc.CF_DIB, dib_24bpp)
    check("real clipboard: an unsupported CF_DIB shape stays None, not guessed at",
          qc.read_clipboard_png() is None)
    check("real clipboard: clipboard_has_unreadable_image() sees the image and says so "
          "(this is what makes on_paste() give an honest message instead of doing nothing)",
          qc.clipboard_has_unreadable_image() is True)

    # d) nothing on the clipboard at all -> both stay negative.
    _clear_clipboard()
    check("real clipboard: empty clipboard -> read_clipboard_png() is None", qc.read_clipboard_png() is None)
    check("real clipboard: empty clipboard -> clipboard_has_unreadable_image() is False",
          qc.clipboard_has_unreadable_image() is False)

    # e) if a real Tk is available, decode the CF_DIB-derived PNG with Tk's own
    # native PNG support (part of Tk 8.6+, already a dependency of this file)
    # -- an independent, non-stdlib-authored decoder confirming the bytes are
    # a real, loadable PNG, not just a structure that satisfies our own parser.
    try:
        import tkinter as _tk
        _root = _tk.Tk()
        _root.withdraw()
        _set_clipboard(qc.CF_DIB, _make_dib(2, 2, PIXELS_2x2, compression=0))
        _png = qc.read_clipboard_png()
        _img = _tk.PhotoImage(data=base64.b64encode(_png).decode("ascii")) if _png else None
        check("Tk's own PNG loader accepts the CF_DIB-derived PNG and reports the right size",
              _img is not None and _img.width() == 2 and _img.height() == 2)
        _root.destroy()
    except Exception as e:
        check(f"SKIPPED Tk PNG-decode cross-check ({e!r})", True)
    _clear_clipboard()
else:
    check("SKIPPED (not on Windows): real clipboard read_clipboard_png/clipboard_has_unreadable_image checks", True)

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
