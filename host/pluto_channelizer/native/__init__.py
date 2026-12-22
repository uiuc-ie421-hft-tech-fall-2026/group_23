"""Small C++ kernels, compiled on first use with the system g++ and loaded via ctypes.

No build step: the shared library is cached in ~/.cache/pluto_channelizer keyed by the
source hash, so editing the .cpp rebuilds it.
"""

from __future__ import annotations

import ctypes
import hashlib
import subprocess
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
CACHE = Path.home() / ".cache" / "pluto_channelizer"
_libs: dict[str, ctypes.CDLL] = {}


def load(name: str) -> ctypes.CDLL:
    if name in _libs:
        return _libs[name]
    src = HERE / f"{name}.cpp"
    h = hashlib.sha1(src.read_bytes()).hexdigest()[:12]
    so = CACHE / f"{name}-{h}.so"
    if not so.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = so.with_suffix(".tmp.so")
        cmd = ["g++", "-O3", "-march=native", "-ffast-math", "-shared", "-fPIC", "-o", str(tmp), str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"building {src.name} failed (needs g++):\n{r.stderr}")
        tmp.rename(so)
    lib = ctypes.CDLL(str(so))
    _libs[name] = lib
    return lib


def ptr(a: np.ndarray, ctype=ctypes.c_double):
    return a.ctypes.data_as(ctypes.POINTER(ctype))
