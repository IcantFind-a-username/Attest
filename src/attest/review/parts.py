"""Share a large change among several sessions, so that every changed line of code has a reader."""

from __future__ import annotations

import re
from collections.abc import Callable
from math import ceil

LINES = 400  # changed lines of code that one session reads
MOST = 12  # sessions; a change that needs more gets larger parts

_NOT_CODE = re.compile(
    r"(^|/)(tests?|__tests__|testing|testdata|spec|specs|e2e|fixtures|docs?|vendor)/"
    r"|(^|/)(test_[^/]*|conftest\.py|go\.sum|LICENSE[^/]*|CHANGELOG[^/]*)$"
    r"|[._](test|spec|tests)\.\w+$"
    r"|(^|/)[\w.-]*[a-z\d.](Tests?|Specs?)(/|\.\w+$)"
    r"|(-lock|\.lock|\.min)\.\w+$"
    r"|\.(lock|md|rst|txt|adoc|snap|svg|map|csv|po|pot|json|ya?ml)$"
    r"|\.(png|gif|jpe?g|ico|webp|woff2?|ttf|otf|eot|pdf|zip|gz|bz2|xz|tar|tgz|jar|class|bin|wasm)$",
)
_FILE = re.compile(r'^(?:---|\+\+\+) "?[ab]/(.*?)"?\t?$')
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def is_code(path: str) -> bool:
    """Whether a defect of the change can hide in this file, going by its name."""
    return not _NOT_CODE.search(path)


def _hunks(diff: str) -> dict[str, list[tuple[int, int, int]]]:
    """For every file the first and the last line of each hunk in head, and its changed lines."""
    files: dict[str, list[tuple[int, int, int]]] = {}
    path, old, new = "", 0, 0  # lines of the present hunk that are still to come
    for line in diff.splitlines():
        if old > 0 or new > 0:
            sign = line[:1]
            old -= sign != "+" and sign != "\\"
            new -= sign != "-" and sign != "\\"
            if sign in "+-" and sign:
                first, last, changed = files[path][-1]
                files[path][-1] = (first, last, changed + 1)
        elif line.startswith("diff --git "):
            path = ""
        elif named := _FILE.match(line):
            path = named[1]
        elif path and (found := _HUNK.match(line)):
            old, new = (int(found[n] or 1) for n in (1, 3))
            start = int(found[2])
            files.setdefault(path, []).append((start, max(start, start + new - 1), 0))
    return files


def split(diff: str, counts: Callable[[str], bool] = is_code) -> list[list[str]]:
    """The parts of a change, each a list of files or of ranges of lines in head. Empty when one
    session can read the change as a whole. ``counts`` tells which files have to be read."""
    files = {path: hunks for path, hunks in sorted(_hunks(diff).items()) if counts(path)}
    total = sum(changed for hunks in files.values() for *_, changed in hunks)
    if total <= 1.5 * LINES:
        return []
    size = max(LINES, ceil(total / (MOST - 2)))
    pieces: list[tuple[str, int]] = []
    for path, hunks in files.items():
        weight = sum(changed for *_, changed in hunks)
        if weight <= 1.5 * size:
            pieces.append((path, weight))
            continue
        pieces += [(f"{path}, lines {a}-{b}", n) for a, b, n in _ranges(hunks, size)]
    parts: list[list[str]] = []
    held = 0
    for name, weight in pieces:
        if not parts or held + weight > 1.25 * size:
            parts.append([])
            held = 0
        parts[-1].append(name)
        held += weight
    return parts


def _ranges(hunks: list[tuple[int, int, int]], size: int) -> list[tuple[int, int, int]]:
    """Neighbouring hunks together up to ``size`` changed lines; a larger hunk is cut."""
    small: list[tuple[int, int, int]] = []
    for first, last, changed in hunks:
        cuts = min(ceil(changed / size), last - first + 1)
        step = ceil((last - first + 1) / cuts)
        for start in range(first, last + 1, step):
            small.append((start, min(last, start + step - 1), ceil(changed / cuts)))
    ranges = small[:1]
    for first, last, changed in small[1:]:
        start, _, held = ranges[-1]
        if held + changed <= size:
            ranges[-1] = (start, last, held + changed)
        else:
            ranges.append((first, last, changed))
    return ranges
