"""Native image clipboard support (Windows; optional Linux clipboard tools)."""

import io
import os
import shutil
import subprocess
import sys


def dib_bytes(image):
    """Windows CF_DIB: BMP without the 14-byte BITMAPFILEHEADER."""
    stream = io.BytesIO()
    image.convert("RGB").save(stream, format="BMP")
    return stream.getvalue()[14:]


def png_bytes(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def copy_windows_image(image, hwnd):
    import ctypes
    from ctypes import wintypes as w

    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def bind(lib, name, args, result):
        f = getattr(lib, name)
        f.argtypes = args
        f.restype = result
        return f

    alloc = bind(kernel, "GlobalAlloc", [w.UINT, ctypes.c_size_t], w.HGLOBAL)
    lock = bind(kernel, "GlobalLock", [w.HGLOBAL], ctypes.c_void_p)
    unlock = bind(kernel, "GlobalUnlock", [w.HGLOBAL], w.BOOL)
    free = bind(kernel, "GlobalFree", [w.HGLOBAL], w.HGLOBAL)
    open_clip = bind(user, "OpenClipboard", [w.HWND], w.BOOL)
    close_clip = bind(user, "CloseClipboard", [], w.BOOL)
    empty = bind(user, "EmptyClipboard", [], w.BOOL)
    set_data = bind(user, "SetClipboardData", [w.UINT, w.HANDLE], w.HANDLE)
    register = bind(user, "RegisterClipboardFormatW", [w.LPCWSTR], w.UINT)
    png_format = register("PNG")
    payloads = [(8, dib_bytes(image))]
    if png_format:
        payloads.append((png_format, png_bytes(image)))
    handles = []
    try:
        # Allocate all data before disturbing the user's existing clipboard.
        for fmt, blob in payloads:
            h = alloc(0x0002, len(blob))  # GMEM_MOVEABLE
            if not h:
                raise OSError("Could not allocate image clipboard memory.")
            handles.append([fmt, h])
            ptr = lock(h)
            if not ptr:
                raise OSError("Could not lock image clipboard memory.")
            try:
                ctypes.memmove(ptr, blob, len(blob))
            finally:
                unlock(h)
        if not open_clip(hwnd):
            raise OSError("Clipboard is busy. Try copying again.")
        try:
            if not empty():
                raise OSError("Could not clear the clipboard.")
            for i, (fmt, h) in enumerate(handles):
                if not set_data(fmt, h):
                    if i == 0:
                        raise OSError("Could not put the roster image on the clipboard.")
                    continue  # CF_DIB already succeeded; PNG is optional.
                handles[i][1] = None  # Windows now owns the successful handle.
        finally:
            close_clip()
    finally:
        for _, h in handles:
            if h:
                free(h)


def copy_image(image, hwnd=0):
    """Copy actual image data, without replacing it with a path or text."""
    if sys.platform == "win32":
        copy_windows_image(image, hwnd)
        return
    if sys.platform.startswith("linux"):
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
            cmd = ["wl-copy", "--type", "image/png"]
        elif os.environ.get("DISPLAY") and shutil.which("xclip"):
            cmd = ["xclip", "-selection", "clipboard", "-t", "image/png", "-i"]
        else:
            raise OSError(
                "Image clipboard needs wl-copy or xclip on Linux. Use Save raid image instead."
            )
        p = subprocess.run(
            cmd,
            input=png_bytes(image),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        if p.returncode:
            raise OSError("Could not copy the image. Try Save raid image instead.")
        return
    raise OSError(
        "Direct image copying is supported on Windows and Linux with clipboard tools. Use Save raid image instead."
    )
