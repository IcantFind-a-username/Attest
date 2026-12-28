"""Extract test names from changed lines. Never import a project for discovery."""

from __future__ import annotations

import ast
import re

OUTSIDE = re.compile(
    r"(?:crypto|security|token|exploit|secret|auth|inject|overflow|redirect|digest|password|malicious|signature|traversal|proxy|hash|vuln|cve|attack|ssl|certificate|cipher|malware|sqli|xss|symlink|remote_code|command_execution|shell_escape|denial_of_service|bypass|unsafe|encryption|decryption|forgery)",
    re.I,
)


def affected(path: str, data: bytes, patch: bytes) -> list[str]:
    tree = ast.parse(data)
    intervals = [
        (int(a), int(a) + int(b or b"1"))
        for a, b in re.findall(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", patch, re.M)
    ]
    result = []
    for top in tree.body:
        group = isinstance(top, ast.ClassDef)
        for fn in top.body if group else [top]:
            if not isinstance(
                fn, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) or not fn.name.startswith("test"):
                continue
            first = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
            if not any(
                start < end and start <= (fn.end_lineno or fn.lineno) and end > first
                for start, end in intervals
            ):
                continue
            name = path + "::" + (top.name + "::" if group else "") + fn.name
            if not OUTSIDE.search(name) and re.fullmatch(r"[a-zA-Z0-9_./:]+", name):
                result.append(name)
    return result
