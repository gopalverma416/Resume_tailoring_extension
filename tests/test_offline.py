"""Offline tests for the loop — no API key, no LaTeX toolchain required.

Run: python -m tests.test_offline   (from the resume-tailor/ directory)

These fake the Anthropic client and the compiler so the loop's control flow
(page retries, JSON-repair retry, LaTeX-fix retry, preamble check) can be
exercised deterministically.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import compile as cm
from src import llm, loop

MASTER = (ROOT / "master.tex").read_text()
KB = (ROOT / "knowledge_base.json").read_text()
JD = (ROOT / "examples" / "backend_engineer_jd.txt").read_text()


class FakeUsage(SimpleNamespace):
    pass


def _usage():
    return FakeUsage(
        input_tokens=100,
        output_tokens=200,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=50,
    )


def _text_block(text):
    return SimpleNamespace(type="text", text=text)


def _payload(tex, changes=None):
    return json.dumps(
        {
            "tex": tex,
            "changes": changes or ["reordered skills to lead with C++"],
            "keywords_covered": ["C++", "PostgreSQL", "multithreading", "GDB"],
            "gaps": ["Kubernetes production experience"],
        }
    )


class FakeMessages:
    """Returns a scripted sequence of responses, one per create() call."""

    def __init__(self, scripts):
        self._scripts = list(scripts)
        self.calls = 0

    def create(self, **kwargs):
        text = self._scripts[min(self.calls, len(self._scripts) - 1)]
        self.calls += 1
        return SimpleNamespace(content=[_text_block(text)], usage=_usage())


class FakeClient:
    def __init__(self, scripts):
        self.messages = FakeMessages(scripts)


def _install_fake_client(monkey_scripts):
    llm.make_client = lambda: FakeClient(monkey_scripts)  # type: ignore


def _fake_compiler(page_sequence):
    """Patch compile_tex to return a scripted page count per call."""
    seq = iter(page_sequence)

    def fake(tex, workdir, stem="tailored"):
        workdir.mkdir(parents=True, exist_ok=True)
        pdf = workdir / f"{stem}.pdf"
        pdf.write_bytes(b"%PDF-1.5 fake")
        return cm.CompileResult(pdf_path=pdf, pages=next(seq), log="")

    cm.compile_tex = fake  # type: ignore


# ---------------------------------------------------------------------------

def test_reaches_one_page(tmp):
    good_tex = MASTER  # preamble identical -> passes integrity check
    _install_fake_client([_payload(good_tex), _payload(good_tex)])
    _fake_compiler([2, 1])  # first compile 2 pages, retry -> 1 page

    out = loop.run(JD, MASTER, KB, tmp, log=lambda m: None)
    assert out.pages == 1, out.pages
    assert out.preamble_ok, out.preamble_note
    assert not out.warnings, out.warnings
    assert "C++" in out.keywords_covered
    print("test_reaches_one_page: PASS")


def test_best_effort_warns(tmp):
    _install_fake_client([_payload(MASTER)] * 6)
    _fake_compiler([2, 2, 2, 2])  # never reaches 1 page
    out = loop.run(JD, MASTER, KB, tmp, log=lambda m: None)
    assert out.pages == 2
    assert any("Could not reach 1 page" in w for w in out.warnings), out.warnings
    print("test_best_effort_warns: PASS")


def test_json_repair_retry(tmp):
    # First response is garbage, repair nudge returns valid JSON.
    _install_fake_client(["not json at all", _payload(MASTER)])
    _fake_compiler([1])
    out = loop.run(JD, MASTER, KB, tmp, log=lambda m: None)
    assert out.pages == 1
    print("test_json_repair_retry: PASS")


def test_preamble_tamper_warns(tmp):
    tampered = MASTER.replace("margin=0.4in", "margin=0.6in")
    _install_fake_client([_payload(tampered)])
    _fake_compiler([1])
    out = loop.run(JD, MASTER, KB, tmp, log=lambda m: None)
    assert not out.preamble_ok
    assert any("Preamble integrity check FAILED" in w for w in out.warnings)
    print("test_preamble_tamper_warns: PASS")


def test_short_jd_refused(tmp):
    try:
        loop.run("too short", MASTER, KB, tmp)
    except ValueError:
        print("test_short_jd_refused: PASS")
        return
    raise AssertionError("short JD should have raised ValueError")


def main():
    import tempfile

    tests = [
        test_reaches_one_page,
        test_best_effort_warns,
        test_json_repair_retry,
        test_preamble_tamper_warns,
        test_short_jd_refused,
    ]
    for t in tests:
        with tempfile.TemporaryDirectory() as d:
            # Re-import fresh references each run since we monkeypatch modules.
            t(Path(d))
    print("\nAll offline tests passed.")


if __name__ == "__main__":
    main()
