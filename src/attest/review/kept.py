"""What the preparation of one review leaves for the next one of the same project.

Most of the time that a review takes in a large project goes into fetching and compiling what the
last one had already fetched and compiled. The folder holds the home that base's steps wrote to
and, where the build tools can go on from it, base's tree. Only steps on base write here: base is
merged code, and a change must not be able to leave anything for the review of another one.
"""

from __future__ import annotations

import fcntl
import json
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from attest.review.sandbox import remove

MAX_AGE_S = 30 * 24 * 3600  # then everything is fetched anew, and what nobody needs is gone


@dataclass
class Kept:
    home: Path
    tree: Path  # there only if an earlier review left one
    failed: list[str] = field(default_factory=list)  # the steps on base that failed this time


@contextmanager
def kept(repo: Path, versions: Sequence[str]) -> Iterator[Kept | None]:
    """The folder, for one review at a time; another one of the same project gets nothing and
    starts from scratch. It is given up when the installed programs changed, or when a step fails
    that did not fail before, for that may be the folder's fault."""
    place = repo / ".attest" / "environments" / "kept"
    place.mkdir(parents=True, exist_ok=True)
    with open(place / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield None
            return
        state = place / "state.json"
        try:
            values = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            values = {}
        now = Kept(place / "home", place / "tree")
        new = values.get("versions") != [*versions] or time.time() - values["since"] > MAX_AGE_S
        if new:
            values = {"versions": [*versions], "since": time.time()}
            remove(now.home)
            remove(now.tree)
        now.home.mkdir(exist_ok=True)
        state.write_text(json.dumps(values), encoding="utf-8")
        yield now
        if not new and not {*now.failed} <= {*values.get("failed", ())}:
            state.unlink()
        else:
            state.write_text(json.dumps(values | {"failed": now.failed}), encoding="utf-8")
