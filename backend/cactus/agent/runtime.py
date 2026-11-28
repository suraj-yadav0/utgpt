"""The shared Cactus engine and its C ABI."""
import ctypes
import os
import platform
import threading
from functools import wraps

lock = threading.RLock()


def synchronized(function):
    @wraps(function)
    def call(*args, **kwargs):
        with lock:
            return function(*args, **kwargs)
    return call


def bind(lib):
    text, integer = ctypes.c_char_p, ctypes.c_int
    signatures = {
        "load": ([text, ctypes.c_uint64], integer),
        "models": ([], integer),
        "last_error": ([], text),
        "describe": ([text, integer, integer, text, text, text, text, integer], integer),
    }
    for name, (arguments, result) in signatures.items():
        try:
            function = getattr(lib, "cactus_" + name)
        except AttributeError as exc:
            raise RuntimeError("incompatible engine: Cactus 4 requires the cactus_* ABI") from exc
        function.argtypes, function.restype = arguments, result
    return lib


def _library_path():
    override = os.environ.get("CACTUS_LIB_PATH")
    if override and os.path.isfile(override):
        return override
    machine = platform.machine().lower()
    arch = "aarch64" if ("aarch64" in machine or "arm64" in machine) else "x86_64"
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "cactus", arch, "libcactus.so"),
        f"/opt/click.ubuntu.com/utgpt.surajyadav/current/assets/cactus/{arch}/libcactus.so",
        os.path.expanduser("~/.cache/cactus/engine/4.1.4/f4ab2741203a282c6e7b89983de2b5e5b2e805a8/libcactus.so"),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    raise RuntimeError("libcactus.so not found; set CACTUS_LIB_PATH")


_lib_handle = None


def _lib(generation=3):
    global _lib_handle
    if _lib_handle is None:
        path = _library_path()
        _lib_handle = bind(ctypes.CDLL(path))
    return _lib_handle
