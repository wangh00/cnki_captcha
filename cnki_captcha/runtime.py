"""Process-local compatibility for older Conda MSVC runtimes on Windows."""
import os
from pathlib import Path
import sys

_HANDLES = []


def prepare_native_runtime():
    if _HANDLES or sys.platform != "win32" or not (Path(sys.base_prefix) / "msvcp140.dll").is_file():
        return
    import ctypes
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll",
                 "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll"):
        path = Path(os.environ["SystemRoot"]) / "System32" / name
        if path.is_file():
            _HANDLES.append(ctypes.WinDLL(str(path)))
