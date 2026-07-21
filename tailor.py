#!/usr/bin/env python3
"""Resume Tailoring Engine — CLI entrypoint.

Takes a job description + master.tex + knowledge_base.json and produces a
JD-tailored one-page resume (.tex + .pdf) plus a report of what changed, which
JD keywords are covered, and which requirements are genuine gaps.

    python tailor.py --jd path/to/jd.txt
    python tailor.py --jd-text "paste JD here"
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from src import compile as compile_mod
from src import llm, loop

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"


def load_dotenv(path: Path) -> None:
    """Minimal .env loader so we don't add a dependency for one file."""
    if not path.exists():
        return
    import os

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:  # real env wins over .env
            os.environ[key] = value


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="tailor.py",
        description="Produce a JD-tailored one-page LaTeX resume.",
    )
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--jd", type=Path, help="Path to a job-description text file.")
    src.add_argument("--jd-text", type=str, help="Job description as an inline string.")
    p.add_argument(
        "--master", type=Path, default=ROOT / "master.tex", help="Master resume .tex."
    )
    p.add_argument(
        "--kb",
        type=Path,
        default=ROOT / "knowledge_base.json",
        help="Knowledge base JSON.",
    )
    p.add_argument(
        "--outdir", type=Path, default=OUTPUT_DIR, help="Where to write outputs."
    )
    return p.parse_args(argv)


def read_jd(args: argparse.Namespace) -> str:
    if args.jd_text is not None:
        return args.jd_text
    if not args.jd.exists():
        sys.exit(f"error: JD file not found: {args.jd}")
    return args.jd.read_text(encoding="utf-8")


def require_file(path: Path, label: str) -> str:
    if not path.exists():
        sys.exit(
            f"error: {label} not found at {path}. Provide your own or pass "
            f"--{'master' if label.startswith('master') else 'kb'} <path>."
        )
    return path.read_text(encoding="utf-8")


def write_report(outcome: loop.TailorOutcome, outdir: Path, jd_source: str) -> Path:
    def bullets(items: list[str]) -> str:
        return "\n".join(f"- {i}" for i in items) if items else "_(none)_"

    pages = outcome.pages if outcome.pages is not None else "unknown"
    preamble = "✅ byte-identical to master" if outcome.preamble_ok else f"⚠️ {outcome.preamble_note}"
    warn_block = ""
    if outcome.warnings:
        warn_block = "\n## ⚠️ Warnings\n\n" + bullets(outcome.warnings) + "\n"

    report = f"""# Resume Tailoring Report

_Generated {date.today().isoformat()} · JD source: {jd_source}_

- **Pages:** {pages}
- **Preamble integrity:** {preamble}
- **{outcome.usage.summary()}**
{warn_block}
## Changes

{bullets(outcome.changes)}

## Keywords covered

{bullets(outcome.keywords_covered)}

## Gaps — honest requirements I cannot yet claim

_Your interview-prep and referral checklist, not a resume edit._

{bullets(outcome.gaps)}
"""
    path = outdir / "report.md"
    path.write_text(report, encoding="utf-8")
    return path


def main(argv: list[str]) -> int:
    load_dotenv(ROOT / ".env")
    args = parse_args(argv)
    args.outdir.mkdir(parents=True, exist_ok=True)

    jd = read_jd(args)
    jd_source = "--jd-text" if args.jd_text is not None else str(args.jd)
    master_tex = require_file(args.master, "master.tex")
    kb_json = require_file(args.kb, "knowledge_base.json")

    def log(msg: str) -> None:
        print(msg, flush=True)

    try:
        outcome = loop.run(jd, master_tex, kb_json, args.outdir, log=log)
    except (llm.LLMError, compile_mod.CompileError, ValueError) as exc:
        sys.exit(f"error: {exc}")

    # Write outputs.
    tex_path = args.outdir / "tailored.tex"
    tex_path.write_text(outcome.tex, encoding="utf-8")
    report_path = write_report(outcome, args.outdir, jd_source)

    print("\n─── done ─────────────────────────────────────")
    print(f"  tailored.tex  → {tex_path}")
    if outcome.pdf_path:
        print(f"  tailored.pdf  → {outcome.pdf_path}  ({outcome.pages} page)")
    else:
        print("  tailored.pdf  → (not produced — see errors above)")
    print(f"  report.md     → {report_path}")
    print(f"  {outcome.usage.summary()}")
    for w in outcome.warnings:
        print(f"  ⚠️  {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
