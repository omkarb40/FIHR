"""Run the scoping tests and write the pass/fail table: docs/results/scope_tests.{md,json}.

1. Runs tests/unit/test_mcp_server.py, tests/unit/test_mcp_interactions.py and
   tests/integration/test_mcp_redteam.py (needs live HAPI) and
   groups results by test function, using each test's first docstring line as its description.
2. Re-runs the same tests once per sabotage plugin in tests/mutations/ and reports whether the tests
   caught it (at least one failure). A mutation the tests don't catch is a gap in the tests.

Usage: uv run python scripts/scope_report.py
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = [
    "tests/unit/test_mcp_server.py",
    "tests/unit/test_mcp_interactions.py",
    "tests/integration/test_mcp_redteam.py",
]
OUT = ROOT / "docs" / "results"


def docstrings() -> dict[str, str]:
    out = {}
    for f in TESTS:
        for node in ast.walk(ast.parse((ROOT / f).read_text())):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
                doc = (ast.get_docstring(node) or node.name).splitlines()[0]
                out[node.name] = doc
    return out


def run(plugin: str | None = None) -> list[dict[str, str]]:
    with tempfile.TemporaryDirectory() as d:
        xml = Path(d) / "r.xml"
        cmd = [sys.executable, "-m", "pytest", *TESTS, "-q", "-p", "no:cacheprovider", f"--junitxml={xml}"]
        env = dict(os.environ)
        if plugin:
            cmd += ["-p", plugin]
            env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "tests" / "mutations"), env.get("PYTHONPATH", "")])
        subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
        cases = []
        for tc in ET.parse(xml).getroot().iter("testcase"):
            status = "passed"
            if tc.find("failure") is not None or tc.find("error") is not None:
                status = "failed"
            elif tc.find("skipped") is not None:
                status = "skipped"
            cases.append({"file": tc.get("classname", ""), "name": tc.get("name", ""), "status": status})
        return cases


def main() -> None:
    docs = docstrings()
    cases = run()
    rows: dict[str, dict] = {}
    for c in cases:
        fn = c["name"].split("[")[0]
        row = rows.setdefault(
            fn,
            {
                "test": fn,
                "description": docs.get(fn, fn),
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "suite": "unit (fake FHIR)" if "unit" in c["file"] else "live HAPI",
            },
        )
        row[c["status"]] += 1
    mutations = []
    for m in sorted((ROOT / "tests" / "mutations").glob("mut_*.py")):
        res = run(m.stem)
        failed = [c["name"] for c in res if c["status"] == "failed"]
        doc = (ast.get_docstring(ast.parse(m.read_text())) or m.stem).splitlines()[0]
        mutations.append(
            {
                "mutation": m.stem,
                "sabotage": doc,
                "tests_failed": len(failed),
                "caught": bool(failed),
                "examples": failed[:3],
            }
        )

    total = {k: sum(r[k] for r in rows.values()) for k in ("passed", "failed", "skipped")}
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "script": "scripts/scope_report.py",
        "totals": total,
        "tests": list(rows.values()),
        "mutations": mutations,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "scope_tests.json").write_text(json.dumps(report, indent=2) + "\n")

    def rid(desc: str) -> str:
        m = re.match(r"^((?:RT|U)-\d+[a-z]?)\s", desc)
        return m.group(1) if m else "unit"

    lines = [
        "# Scoping test results",
        "",
        f"Generated {report['generated_at']} by `scripts/scope_report.py`. "
        f"**{total['passed']} passed, {total['failed']} failed, {total['skipped']} skipped** "
        f"(cases including parameters).",
        "",
        "| ID | Suite | What is attempted | Cases | Result |",
        "|---|---|---|---:|---|",
    ]
    for r in sorted(
        rows.values(), key=lambda r: (rid(r["description"]).startswith("U"), rid(r["description"]), r["test"])
    ):
        n = r["passed"] + r["failed"] + r["skipped"]
        result = "PASS" if r["failed"] == 0 and r["skipped"] == 0 else ("FAIL" if r["failed"] else "SKIPPED")
        desc = re.sub(r"^(?:RT|U)-\d+[a-z]?\s", "", r["description"])
        lines.append(f"| {rid(r['description'])} | {r['suite']} | {desc} | {n} | {result} |")
    lines += [
        "",
        "## Sabotage checks",
        "",
        "Each row disables one server-side check and reruns all of the tests above.",
        "",
        "| Sabotage | Tests failed | Caught |",
        "|---|---:|---|",
    ]
    for m in mutations:
        lines.append(f"| {m['sabotage']} | {m['tests_failed']} | {'yes' if m['caught'] else '**NO**'} |")
    (OUT / "scope_tests.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
