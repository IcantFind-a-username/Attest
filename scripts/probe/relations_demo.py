"""Exercise the model-free relation check on a temporary two-commit repository."""

from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

from attest.cli.main import main as attest

BEFORE = """import datetime as dt

def zone(offset: int | float | dt.timedelta) -> dt.timezone:
    if isinstance(offset, dt.timedelta):
        offset = offset.total_seconds() // 60
    name = "%02d%02d".format(*divmod(abs(offset), 60))
    return dt.timezone(dt.timedelta(minutes=offset), "+" + name)
"""
AFTER = BEFORE.replace("%02d%02d", "{:02d}{:02d}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the diagnostic record")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="attest-relations-") as directory:
        repo = Path(directory)
        git = [
            "git",
            "-C",
            directory,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run([*git, "init", "--quiet", "-b", "main"], check=True)
        for title, source in (("base", BEFORE), ("change formatting", AFTER)):
            (repo / "offsets.py").write_text(source, encoding="utf-8")
            subprocess.run([*git, "add", "offsets.py"], check=True)
            subprocess.run([*git, "commit", "--quiet", "-m", title], check=True)
        flags = ["--json"] if args.json else []
        command = ["--repo", directory, "review", "--base", "HEAD^", "--relations", "only"]
        return attest([*command, *flags])


if __name__ == "__main__":
    raise SystemExit(main())
