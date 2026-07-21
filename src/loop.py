"""The tailor -> compile -> recompile-until-1-page loop. This is the product.

A single API call returns text; it cannot run pdflatex or verify page count.
So we wrap the model call in a local compile loop that keeps tightening until
the PDF is exactly one page (or we exhaust our retries and warn).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import compile as compile_mod
from . import llm, prompts

MAX_PAGE_RETRIES = 4
MAX_JSON_RETRIES = 1
MAX_LATEX_FIX_RETRIES = 1

# A callback the CLI supplies to print progress; defaults to no-op for tests.
Logger = Callable[[str], None]


@dataclass
class TailorOutcome:
    tex: str
    pdf_path: Path | None
    pages: int | None
    changes: list[str] = field(default_factory=list)
    keywords_covered: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    usage: llm.Usage = field(default_factory=llm.Usage)
    preamble_ok: bool = True
    preamble_note: str = ""
    warnings: list[str] = field(default_factory=list)


def _send_with_json_retry(
    send: Callable[[], dict[str, Any]],
    convo: llm.Conversation,
    log: Logger,
) -> dict[str, Any]:
    """Run a send; on a JSON parse failure, retry once with a repair nudge."""
    try:
        return send()
    except llm.LLMError as exc:
        log(f"  ! {exc} — retrying with a valid-JSON nudge")
        for _ in range(MAX_JSON_RETRIES):
            try:
                return convo.send_followup(prompts.json_repair_prompt())
            except llm.LLMError as exc2:
                exc = exc2
        raise


def run(
    jd: str,
    master_tex: str,
    kb_json: str,
    workdir: Path,
    log: Logger = lambda _msg: None,
) -> TailorOutcome:
    """Execute the full tailoring loop and return the final outcome.

    Raises on unrecoverable errors (no API key, no compiler, JSON that never
    parses). A failure to reach one page is NOT fatal — it warns and returns
    best effort.
    """
    if not jd.strip() or len(jd.split()) < 20:
        raise ValueError(
            "The job description looks empty or too short. Paste a real JD "
            "(role, responsibilities, requirements) and try again."
        )

    client = llm.make_client()
    convo = llm.Conversation(
        client=client, model=llm.DEFAULT_MODEL, master_tex=master_tex, kb_json=kb_json
    )

    log(f"→ Calling {llm.DEFAULT_MODEL} to tailor the resume…")
    result = _send_with_json_retry(lambda: convo.send_initial(jd), convo, log)

    warnings: list[str] = []
    compile_res: compile_mod.CompileResult | None = None
    latex_fixes_used = 0

    for attempt in range(1, MAX_PAGE_RETRIES + 1):
        try:
            compile_res = compile_mod.compile_tex(result["tex"], workdir)
        except compile_mod.CompileError as exc:
            if not exc.log or latex_fixes_used >= MAX_LATEX_FIX_RETRIES:
                # No compiler at all, or we already spent our fix budget.
                raise
            latex_fixes_used += 1
            log(f"  ! compile failed — asking the model to fix LaTeX syntax only")
            result = _send_with_json_retry(
                lambda: convo.send_followup(prompts.latex_fix_prompt(exc.log)),
                convo,
                log,
            )
            continue

        log(f"  compiled → {compile_res.pages} page(s) [attempt {attempt}]")
        if compile_res.pages == 1:
            break
        if attempt == MAX_PAGE_RETRIES:
            warnings.append(
                f"Could not reach 1 page in {MAX_PAGE_RETRIES} tries "
                f"(best effort: {compile_res.pages} pages)."
            )
            break

        log(f"  → {compile_res.pages} pages; asking the model to tighten content")
        result = _send_with_json_retry(
            lambda: convo.send_followup(prompts.retry_prompt(compile_res.pages)),
            convo,
            log,
        )

    preamble_ok, preamble_note = compile_mod.preamble_unchanged(master_tex, result["tex"])
    if not preamble_ok:
        warnings.append(f"Preamble integrity check FAILED — {preamble_note}")

    return TailorOutcome(
        tex=result["tex"],
        pdf_path=compile_res.pdf_path if compile_res else None,
        pages=compile_res.pages if compile_res else None,
        changes=result.get("changes", []),
        keywords_covered=result.get("keywords_covered", []),
        gaps=result.get("gaps", []),
        usage=convo.usage,
        preamble_ok=preamble_ok,
        preamble_note=preamble_note,
        warnings=warnings,
    )
