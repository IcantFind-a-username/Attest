"""A large change is shared among several sessions, so that every changed line has a reader."""

from __future__ import annotations

from attest.review.parts import LINES, MOST, is_code, split


def diff(**files: list[int]) -> str:
    """Files whose hunks change that many lines each."""
    text = []
    for name, hunks in files.items():
        path = name.replace("__", "/").replace("_DOT_", ".")
        text += [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}"]
        at = 1
        for size in hunks:
            text += [f"@@ -{at},1 +{at},{size} @@", " x", *["+--y"] * (size - 1), "---z"]
            at += size + 50
    return "\n".join(text) + "\n"


def test_a_change_that_one_session_can_read_stays_whole() -> None:
    assert split(diff(a_DOT_py=[LINES], b_DOT_go=[LINES // 3])) == []


def test_parts_keep_neighbours_together_and_leave_no_code_out() -> None:
    parts = split(diff(
        api__a_DOT_go=[LINES // 2], api__b_DOT_go=[LINES // 2], web__c_DOT_ts=[LINES // 2],
        web__d_DOT_ts=[LINES // 2 - 9], tests__test_a_DOT_py=[9000], docs__x_DOT_md=[9000],
    ))
    assert parts == [["api/a.go", "api/b.go"], ["web/c.ts", "web/d.ts"]]


def test_a_large_file_is_cut_between_its_hunks_and_a_large_hunk_inside() -> None:
    third = LINES // 3
    parts = split(diff(a_DOT_py=[third] * 6))
    assert len(parts) == 2 and all(len(part) == 1 for part in parts)
    assert parts[0][0].startswith("a.py, lines 1-") and parts[1][0].startswith("a.py, lines ")
    whole = split(diff(new_DOT_rs=[3 * LINES]))
    ends = [tuple(map(int, part[0].split("lines ")[1].split("-"))) for part in whole]
    assert len(ends) == 3 and ends[0][0] == 1 and ends[-1][1] >= 3 * LINES
    assert all(one[1] + 1 == other[0] for one, other in zip(ends, ends[1:], strict=False))


def test_the_number_of_sessions_has_an_end_and_the_parts_grow_instead() -> None:
    files = {f"m{n:03}_DOT_py": [LINES] for n in range(5 * MOST)}
    parts = split(diff(**files))
    assert len(parts) <= MOST
    assert sum(parts, []) == [f"m{n:03}.py" for n in range(5 * MOST)]


def test_what_counts_as_code() -> None:
    for path in ("a.py", "src/x.go", "web/App.vue", "Makefile", "lib/contest.c", "latest/a.rb",
                 "src/TestRunner.java", "src/Contest.cs"):
        assert is_code(path), path
    for path in (
        "x_test.go", "web/a.spec.ts", "src/__tests__/a.js", "tests/a.py", "conftest.py",
        "package-lock.json", "Cargo.lock", "go.sum", "README.md", "a.min.js", "x.snap", "i.svg",
        "src/test/java/a/Util.java", "okio/src/jvmTest/kotlin/Zip.kt", "test/Polly.Core.Tests/A.cs",
        "Polly.Core.Tests/A.cs", "x/BufferTest.kt", "x/BufferTests.cs", "BufferSpec.scala",
        "res/a.zip", "i.webp", "lib/x.jar",
    ):
        assert not is_code(path), path
