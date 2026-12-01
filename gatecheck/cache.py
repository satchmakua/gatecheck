"""On-disk completion cache: skip re-calling a model for an unchanged call across runs.

A call is keyed by its (model, messages, options). Each key is one JSON file, named by a
SHA-256 of the key, in a directory you choose (`--cache-dir`). Writes are atomic (write a
unique temp file, then `os.replace`) so an interrupted run can't leave a half-written
entry, and an unreadable or corrupt entry is treated as a miss rather than raising. A small
in-process layer avoids re-reading/re-writing the same key within a run.

Like the in-memory cache, dedup is best-effort under concurrency (the get/set is a
check-then-act) and never affects correctness -- only whether a duplicate call is avoided.
"""

import hashlib
import json
import os
import tempfile

from .types import Completion

# The Completion fields we persist and restore. `cost` is not stored -- it is
# recomputed from tokens at read time, so a pricing change takes effect without
# invalidating the cache.
_FIELDS = ("text", "model", "provider", "prompt_tokens", "completion_tokens", "latency_s")

CacheKey = tuple[str, str, str]
"""A cache key: (full model id, messages as JSON, options as JSON)."""


class DiskCache:
    """A completion cache that persists across runs as one JSON file per key.

    Supports `cache.get(key)` and `cache[key] = completion`, like the in-memory dict the
    runner uses when no directory is given.

    Args:
        directory: Where the entries live. Created if missing.
    """

    def __init__(self, directory: str) -> None:
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self._mem: dict[CacheKey, Completion] = {}  # within-run layer

    def _path(self, key: CacheKey) -> str:
        digest = hashlib.sha256("\x00".join(key).encode("utf-8")).hexdigest()
        return os.path.join(self.dir, digest + ".json")

    def get(self, key: CacheKey) -> Completion | None:
        """Look up a cached completion.

        Args:
            key: The call's key.

        Returns:
            The cached completion, or None on a miss. A missing or corrupt entry is a
            miss, never an error.
        """
        if key in self._mem:
            return self._mem[key]
        try:
            with open(self._path(key), encoding="utf-8") as f:
                data = json.load(f)
            comp = Completion(**{k: data[k] for k in _FIELDS})
        except (OSError, ValueError, KeyError, TypeError):
            return None  # missing or corrupt -> treat as a miss
        self._mem[key] = comp
        return comp

    def __setitem__(self, key: CacheKey, comp: Completion) -> None:
        self._mem[key] = comp
        record = {k: getattr(comp, k) for k in _FIELDS}
        # keep the key components in the file for debuggability / grep
        record["_key"] = {"model": key[0], "messages": key[1], "options": key[2]}
        # Best-effort: any write failure (dir vanished/read-only/full) must not
        # break the run -- so mkstemp is inside the try too, not just the write.
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f)
            os.replace(tmp, self._path(key))  # atomic on the same filesystem
        except OSError:
            if tmp is not None:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
