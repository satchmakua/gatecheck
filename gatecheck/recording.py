"""Record the model calls a run makes, and replay them offline.

`record(path)` runs a block with every httpx call recorded by Kinescope, then writes the
recording to `path` as a bundle: one file to keep with the results or commit next to a
suite. `replay(path)` runs the same block against that bundle: each call is answered from
the recording, so the run needs no API key, costs nothing, and gives the same answers.

That is what lets a gate on an application run in CI. Record once with real keys; from then
on a change to the code after the model calls (parsing, rules, combining) is gated offline.
A change to a prompt changes the request, so it no longer matches the recording: the replay
reports a divergence, and the run has to be recorded again.

Only httpx traffic is recorded. Calls made with `requests`, raw aiohttp, or from a
subprocess are not, and on replay they would go to the network.

Kinescope is an optional dependency: `pip install "gatecheck[record]"` (Python 3.11+).
"""

import contextlib
import os
import shutil
import tempfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from .pricing import cost_usd

MIN_KINESCOPE = (0, 0, 4)

# Kinescope names providers the OpenTelemetry way; pricing.py uses gatecheck's own ids.
_PROVIDERS = {"openai": "openai", "anthropic": "anthropic", "gcp.gemini": "gemini",
              "ollama": "ollama"}

_current: "Recording | None" = None


class RecordingUnavailable(RuntimeError):
    """Raised when --record / --replay is asked for and Kinescope isn't installed."""


class BadRecording(RuntimeError):
    """Raised when the file given to replay is missing or isn't a recording."""


@dataclass
class Usage:
    """What the model calls in a stretch of a recording added up to.

    Attributes:
        prompt_tokens: Input tokens across the calls.
        completion_tokens: Output tokens across the calls.
        cost_usd: USD cost of the calls, for the models `pricing.PRICING` knows.
        calls: How many model calls there were.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0


def _kinescope() -> ModuleType:
    """Import Kinescope, checking it is new enough.

    Returns:
        The `kinescope` module.

    Raises:
        RecordingUnavailable: If Kinescope isn't installed or is older than
            `MIN_KINESCOPE`.
    """
    try:
        import kinescope
    except ImportError as exc:
        raise RecordingUnavailable(
            'recording needs Kinescope: pip install "gatecheck[record]" (Python 3.11 or later)'
        ) from exc
    version = tuple(int(part) for part in kinescope.__version__.split(".")[:3] if part.isdigit())
    if version < MIN_KINESCOPE:
        wanted = ".".join(str(n) for n in MIN_KINESCOPE)
        raise RecordingUnavailable(
            f"recording needs Kinescope {wanted} or later (found {kinescope.__version__}): "
            'pip install -U "gatecheck[record]"'
        )
    return cast(ModuleType, kinescope)


class Recording:
    """A run being recorded or replayed.

    Args:
        session: The Kinescope session doing the recording or replay. (Kinescope is an
            optional dependency, so its session type isn't imported here.)
        mode: "record" or "replay".
    """

    def __init__(self, session: Any, mode: str) -> None:
        self._session = session
        self.mode = mode  # "record" or "replay"

    @property
    def run_id(self) -> str:
        """The Kinescope run id of the recording."""
        return cast(str, self._session.run_id)

    @property
    def divergences(self) -> list[dict[str, Any]]:
        """Where a replay stopped matching its recording. Always empty while recording."""
        return list(self._session.divergences) if self.mode == "replay" else []

    def mark(self) -> int:
        """Mark the current position in the recording.

        Returns:
            A position to measure usage from with `usage_since`.
        """
        return len(self._session.events) if self.mode == "record" else 0

    def usage_since(self, mark: int) -> Usage:
        """Add up the tokens and cost of the calls recorded since `mark`.

        Args:
            mark: A position from `mark()`.

        Returns:
            The usage. A replayed run made no calls, so its usage is zero.
        """
        usage = Usage()
        if self.mode != "record":
            return usage
        for event in self._session.events[mark:]:
            if event.kind != "llm":
                continue
            meta = event.meta
            tokens_in = int(meta.get("gen_ai.usage.input_tokens", 0) or 0)
            tokens_out = int(meta.get("gen_ai.usage.output_tokens", 0) or 0)
            usage.calls += 1
            usage.prompt_tokens += tokens_in
            usage.completion_tokens += tokens_out
            provider = _PROVIDERS.get(meta.get("gen_ai.system"))
            model = meta.get("gen_ai.request.model") or meta.get("gen_ai.response.model")
            if provider and model:
                usage.cost_usd += cost_usd(f"{provider}:{model}", tokens_in, tokens_out)
        usage.cost_usd = round(usage.cost_usd, 6)
        return usage



def current() -> Recording | None:
    """Return the recording in progress.

    Returns:
        The recording or replay running now, or None.
    """
    return _current


def placeholder_key() -> str | None:
    """Return a stand-in API key while a run is being replayed.

    A replay sends nothing, so it must work where there are no secrets (CI on a pull
    request). Providers refuse to build a request without a key, so during a replay they
    are handed this instead. Headers aren't part of what a recording matches on.

    Returns:
        The placeholder during a replay, otherwise None.
    """
    return "replayed-no-key" if _current is not None and _current.mode == "replay" else None


@contextlib.contextmanager
def _active(recording: Recording) -> Iterator[Recording]:
    """Make `recording` the current one for the duration of the block.

    Args:
        recording: The recording to make current.

    Yields:
        The same recording.

    Raises:
        RuntimeError: If another run is already being recorded or replayed.
    """
    global _current
    if _current is not None:
        raise RuntimeError("a run is already being recorded or replayed")
    _current = recording
    try:
        yield recording
    finally:
        _current = None


def _discard(store: Any, workdir: str) -> None:
    """Close the working store and remove it. The bundle, if one was written, is the record.

    Args:
        store: The Kinescope store to close.
        workdir: The temporary folder holding it.
    """
    db = getattr(store, "db", None)
    if db is not None:
        with contextlib.suppress(Exception):
            db.close()  # an open SQLite file can't be deleted on Windows
    shutil.rmtree(workdir, ignore_errors=True)


@contextlib.contextmanager
def record(path: str | Path, label: str = "gatecheck") -> Iterator[Recording]:
    """Record every httpx call made in the block, then write the bundle to `path`.

    The bundle is written only if the block finishes without an error. Kinescope refuses to
    write one that contains the value of a credential-looking environment variable
    (`kinescope.SecretLeakError`). In that case nothing is left at `path`: a file from an
    earlier run is removed too, so it can't be mistaken for a recording of this one.

    Args:
        path: Where to write the bundle. Parent folders are created.
        label: The name Kinescope gives the recorded run.

    Yields:
        The recording in progress.

    Raises:
        BaseException: Whatever writing the bundle raised (`kinescope.SecretLeakError`,
            say), after the partial file and any earlier one at `path` are removed.
    """
    kinescope = _kinescope()
    from kinescope.store.local import LocalStore

    path = Path(path)
    workdir = tempfile.mkdtemp(prefix="gatecheck-record-")
    store = LocalStore(Path(workdir) / "store")
    try:
        with kinescope.record(label, store=store, capture=["httpx"]) as session:
            with _active(Recording(session, "record")) as recording:
                yield recording
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        try:
            kinescope.export_bundle(session.run_id, partial, store)
            os.replace(partial, path)
        except BaseException:
            partial.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            raise
    finally:
        _discard(store, workdir)


@contextlib.contextmanager
def replay(path: str | Path) -> Iterator[Recording]:
    """Answer every httpx call in the block from the bundle at `path`. Nothing goes out.

    Every httpx client is routed through the recording whether or not the bundle was made
    that way, so a bundle recorded by hand with `kinescope.http_client()` replays offline
    too.

    Args:
        path: The bundle to replay.

    Yields:
        The replay in progress; read its `divergences` after the block.

    Raises:
        BadRecording: If the file is missing or isn't a bundle.
    """
    kinescope = _kinescope()
    from kinescope.store.local import LocalStore

    path = Path(path)
    if not path.is_file():
        raise BadRecording(f"no such recording: {path}")
    workdir = tempfile.mkdtemp(prefix="gatecheck-replay-")
    store = LocalStore(Path(workdir) / "store")
    try:
        try:
            run_id = kinescope.import_bundle(path, store)
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise BadRecording(f"{path} is not a recording ({exc})") from exc
        with kinescope.replay(run_id, store=store) as session:
            kinescope.patch()  # nothing httpx sends may reach the network during a replay
            with _active(Recording(session, "replay")) as recording:
                yield recording
    finally:
        _discard(store, workdir)
