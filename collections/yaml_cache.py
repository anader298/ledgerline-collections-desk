"""One parse per version of a YAML file (config.yaml, rules.yaml).

Drafting read config.yaml once per draft (46 parses, about 2.4 s of every queue build). The cache key is the file's
path, modification time and size, so an edit is picked up on the next read. Callers get a deep copy: changing the
returned dict never changes the cached one.
"""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

_CACHE: dict[str, tuple[tuple[int, int], object]] = {}


def load(path) -> object:
    p = Path(path)
    st = p.stat()
    sig = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(str(p))
    if hit is None or hit[0] != sig:
        hit = (sig, yaml.safe_load(p.read_text()))
        _CACHE[str(p)] = hit
    return copy.deepcopy(hit[1])
