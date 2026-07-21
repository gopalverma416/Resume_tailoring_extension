"""LaTeX compilation + page counting + preamble-integrity checks.

Compilation prefers `tectonic` (single self-contained binary) and falls back
to `pdflatex`. Page counting prefers `pdfinfo`, then pypdf, then a pure-Python
PDF parse so the tool works even on a bare box.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class CompileError(RuntimeError):
    """Raised when neither compiler is available or the .tex won't build."""

    def __init__(self, message: str, log: str = ""):
        super().__init__(message)
        self.log = log


@dataclass
class CompileResult:
    pdf_path: Path
    pages: int
    log: str


def _which_compiler() -> tuple[str, str] | None:
    """Return (name, path) for the first available compiler, else None."""
    for name in ("tectonic", "pdflatex"):
        path = shutil.which(name)
        if path:
            return name, path
    return None


def compile_tex(tex: str, workdir: Path, stem: str = "tailored") -> CompileResult:
    """Compile `tex` to a PDF inside `workdir`, returning path + page count.

    Raises CompileError on a missing toolchain or a build failure (with the
    compiler log attached for the fix-retry path).
    """
    workdir.mkdir(parents=True, exist_ok=True)
    tex_path = workdir / f"{stem}.tex"
    tex_path.write_text(tex, encoding="utf-8")

    compiler = _which_compiler()
    if compiler is None:
        raise CompileError(
            "No LaTeX compiler found. Install 'tectonic' (recommended, single "
            "binary: https://tectonic-typesetting.github.io) or 'pdflatex' "
            "(TeX Live / MiKTeX)."
        )

    name, path = compiler
    if name == "tectonic":
        log = _run_tectonic(path, tex_path, workdir)
    else:
        log = _run_pdflatex(path, tex_path, workdir)

    pdf_path = workdir / f"{stem}.pdf"
    if not pdf_path.exists():
        raise CompileError(f"{name} produced no PDF", log=log)

    return CompileResult(pdf_path=pdf_path, pages=count_pages(pdf_path, log), log=log)


def _run_tectonic(binary: str, tex_path: Path, workdir: Path) -> str:
    proc = subprocess.run(
        [binary, "--keep-logs", "--outdir", str(workdir), str(tex_path)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    log = proc.stdout + proc.stderr
    if proc.returncode != 0:
        raise CompileError("tectonic failed to compile the .tex", log=log)
    return log


def _run_pdflatex(binary: str, tex_path: Path, workdir: Path) -> str:
    # Run twice so page counters / references settle. -halt-on-error surfaces
    # the failure instead of dropping into interactive mode.
    log = ""
    for _ in range(2):
        proc = subprocess.run(
            [
                binary,
                "-interaction=nonstopmode",
                "-halt-on-error",
                "-output-directory",
                str(workdir),
                str(tex_path),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        log = proc.stdout + proc.stderr
        if proc.returncode != 0:
            raise CompileError("pdflatex failed to compile the .tex", log=log)
    return log


def count_pages(pdf_path: Path, log: str = "") -> int:
    """Count PDF pages, trying the most reliable method available first."""
    for strategy in (_pages_via_pdfinfo, _pages_via_pypdf, _pages_via_regex):
        pages = strategy(pdf_path)
        if pages:
            return pages
    # As a final fallback, parse a page count out of the compiler log.
    match = re.search(r"\((\d+)\s+pages?", log)
    if match:
        return int(match.group(1))
    raise CompileError("could not determine page count of the compiled PDF")


def _pages_via_pdfinfo(pdf_path: Path) -> int | None:
    if not shutil.which("pdfinfo"):
        return None
    proc = subprocess.run(
        ["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=30
    )
    match = re.search(r"^Pages:\s+(\d+)", proc.stdout, re.MULTILINE)
    return int(match.group(1)) if match else None


def _pages_via_pypdf(pdf_path: Path) -> int | None:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except ImportError:
            return None
    try:
        return len(PdfReader(str(pdf_path)).pages)
    except Exception:
        return None


def _pages_via_regex(pdf_path: Path) -> int | None:
    """Pure-Python fallback: count /Type /Page objects in the raw PDF.

    Good enough for the single-page check; avoids a hard poppler/pypdf dep.
    """
    try:
        raw = pdf_path.read_bytes()
    except OSError:
        return None
    # /Count in the page-tree root is authoritative when present.
    count = re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", raw)
    if count:
        return max(int(c) for c in count)
    # Otherwise count leaf page objects (avoid matching /Pages).
    leaves = re.findall(rb"/Type\s*/Page\b(?!s)", raw)
    return len(leaves) or None


# ---------------------------------------------------------------------------
# Preamble-integrity check (Definition of Done: content-only diff)
# ---------------------------------------------------------------------------

_BEGIN_DOC = r"\begin{document}"


def extract_preamble(tex: str) -> str:
    """Everything up to and including \\begin{document}."""
    idx = tex.find(_BEGIN_DOC)
    if idx == -1:
        return tex  # no document body; treat the whole thing as preamble
    return tex[: idx + len(_BEGIN_DOC)]


def preamble_unchanged(master_tex: str, tailored_tex: str) -> tuple[bool, str]:
    """Assert the tailored preamble is byte-identical to the master's.

    Returns (ok, message). This enforces the hard rule that only content —
    never fonts/margins/spacing/packages — may change.
    """
    master_pre = extract_preamble(master_tex)
    tailored_pre = extract_preamble(tailored_tex)
    if master_pre == tailored_pre:
        return True, "preamble byte-identical to master.tex"

    # Produce a compact first-difference report for the warning.
    for lineno, (a, b) in enumerate(
        zip(master_pre.splitlines(), tailored_pre.splitlines()), start=1
    ):
        if a != b:
            return False, (
                f"preamble differs at line {lineno}:\n  master:   {a!r}\n  tailored: {b!r}"
            )
    return False, "preamble length differs from master.tex (lines added/removed)"
