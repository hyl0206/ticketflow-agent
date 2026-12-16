"""Reproduce the offline acceptance record without persisting raw test output."""

import argparse
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def checks(directory):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("OPENAI_", "LANGSMITH_", "LANGCHAIN_"))
    }
    env.update(
        MODEL_MODE="mock",
        ALLOW_PAID_API="false",
        LANGSMITH_TRACING="false",
        COVERAGE_FILE=str(directory / ".coverage"),
    )
    commands = [
        ["ruff", "check", "."],
        ["ruff", "format", "--check", "."],
        ["ruff", "check", "--select", "S,B,ASYNC,LOG", "src"],
        ["ty", "check", "src/ticketflow_agent"],
    ]
    for args in commands:
        subprocess.run([sys.executable, "-m", *args], check=True, env=env)
    xml = directory / "tests.xml"
    coverage = directory / "coverage.json"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            f"--junitxml={xml}",
            "--cov=ticketflow_agent",
            f"--cov-report=json:{coverage}",
        ],
        env=env,
        check=True,
    )
    tree = ET.parse(xml)
    cases = tree.findall(".//testcase")
    totals = json.loads(coverage.read_text())["totals"]
    skipped = len(tree.findall(".//skipped"))
    return {
        "python": platform.python_version(),
        "model": "mock",
        "packages": {
            p: importlib.metadata.version(p) for p in ("pytest", "pytest-cov", "ruff", "ty")
        },
        "checked": [" ".join(cmd) for cmd in commands],
        "tests": len(cases),
        "passed": len(cases) - skipped,
        "skipped": skipped,
        "failed": len(tree.findall(".//failure")),
        "errors": len(tree.findall(".//error")),
        "by_module": dict(Counter(t.attrib["classname"] for t in cases)),
        "src_statements": totals["num_statements"],
        "src_covered": totals["covered_lines"],
        "coverage_percent": round(totals["percent_covered"], 2),
        "pretrained_vectors_available": Path("var/fasttext-zh.npz").is_file(),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=Path("var/acceptance.json"))
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="tf-check-") as tmp:
        result = checks(Path(tmp))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print("Accepted:", result["passed"], "Skipped:", result["skipped"])


if __name__ == "__main__":
    main()
