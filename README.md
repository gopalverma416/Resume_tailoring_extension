# Resume Tailoring Engine

A personal CLI that takes a job description and produces a **JD-tailored, one-page
LaTeX resume** (`.tex` + compiled `.pdf`), plus a short report of what changed,
which JD keywords are now covered, and which requirements are genuine gaps.

Autofill is out of scope (Simplify handles form-filling). This tool does the one
thing Simplify does mediocrely: honest, JD-specific resume tailoring.

## The core idea

The value isn't the prompt — it's the **local compile-and-recompile loop** around
it. A single API call returns text; it can't run `pdflatex` or verify page count.
So the tool:

1. Sends JD + `master.tex` + `knowledge_base.json` → Claude → tailored `.tex`
2. Compiles it locally (`tectonic`, falling back to `pdflatex`)
3. Checks the page count
4. If > 1 page, sends the `.tex` back asking it to tighten **content only** → recompiles
5. Loops until `Pages: 1`, then writes the final `.tex` + `.pdf` + report

## Two sources of truth (the honesty model)

Both are approved, truthful. The tool may surface anything from either; it may
**never** invent anything outside both.

- **`master.tex`** — the polished one-page resume.
- **`knowledge_base.json`** — everything true about you that didn't fit on one page.

**KB-rescue:** when the JD needs a keyword that's not on the master resume, the
tool checks the KB. If it's there, it's honest → it surfaces onto the resume,
paying for the space with a net-equal cut of a weaker line. Only if it's in
neither source is it a real **Gap**. Growing the KB shrinks your gaps list.

## Setup

```bash
cd resume-tailor
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# edit .env and set ANTHROPIC_API_KEY=...
```

You also need a LaTeX compiler for the PDF/loop steps:

- **tectonic** (recommended, single self-contained binary):
  https://tectonic-typesetting.github.io — no full TeX Live install.
- or **pdflatex** (TeX Live / MiKTeX) as a fallback.

Page counting uses `pdfinfo` (poppler-utils) if present, then `pypdf` if
installed, then a pure-Python PDF parse — so it works even on a bare box.

## Usage

```bash
python tailor.py --jd path/to/jd.txt
# or
python tailor.py --jd-text "paste the full JD here"
```

Optional flags: `--master`, `--kb`, `--outdir`.

Outputs land in `output/`:

- `tailored.tex` — content-tailored, preamble byte-identical to `master.tex`
- `tailored.pdf` — exactly one page (the loop enforces it)
- `report.md` — Changes / Keywords covered / Gaps, plus token cost

## How it stays honest

- The system prompt forbids inventing anything outside the two sources.
- Only **content** changes — the tool asserts the tailored **preamble is
  byte-identical** to the master (fonts/margins/packages/spacing untouched) and
  warns loudly if not.
- `gaps` lists only requirements absent from **both** sources — your interview-prep
  and referral checklist, not a resume edit.

## Cost

Sonnet with prompt caching on the master + KB (identical every run) keeps a
typical tailoring run around **$0.02–0.05**. Every run logs input/output/cache
tokens and an estimated cost.

## Project layout

```
resume-tailor/
├── master.tex              # your one-page master resume
├── knowledge_base.json     # your truthful off-resume facts
├── tailor.py               # CLI entrypoint
├── src/
│   ├── llm.py              # Anthropic call + prompt caching + cost logging
│   ├── compile.py          # tectonic/pdflatex compile + page count + preamble check
│   ├── loop.py             # tailor → compile → recompile-until-1-page
│   └── prompts.py          # the tailoring prompt + retry/repair prompts
├── output/                 # generated tailored.tex / .pdf / report.md
├── requirements.txt
├── .env.example
└── README.md
```

## Model string

Defaults to `claude-sonnet-5`. Model strings change — verify the latest at
https://docs.claude.com/en/api/overview. Override with the `RESUME_TAILOR_MODEL`
env var without touching code.
