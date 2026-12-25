# paper-review — current product design

> 소속: **개인** — 회사(Nota) 인프라·S3에 데이터를 올리지 않는다.
> Updated: 2026-11-17. This document describes the current implementation; use
> the code and tests as the contract when behavior changes.

## Product goal

paper-review is a local-first workspace for reviewing three kinds of source:

| `content_type` | Source | Review rubric |
|---|---|---|
| `paper` | arXiv or PDF | `skills/paper-review/SKILL.md` |
| `blog` | Engineering, release, or technical blog | `skills/blog-review/SKILL.md` |
| `article` | News, essays, product/technology reviews, other web pages | `skills/article-review/SKILL.md` |

The source is ingested once, reviewed in a shared workbench, optionally turned
into a structured report, and exported as a draft. Each content type has its own
review rubric; ingest, workbench, report, library, and publish mechanics are
shared.

## User workflow

```text
arXiv / PDF / URL → classify + extract → workbench → analyze and discuss
                 → report → publish draft
```

- `paper-review init <source>` extracts a paper or web page and creates the
  review folder. Web sources are classified as `blog` or `article`; an explicit
  `--content-type` overrides classification.
- The gallery (`/`) is the library and settings surface. The detail page
  (`/paper/<slug>`) provides the source, workbench editor, Claude chat, analysis,
  report, and publish actions.
- Analysis and chat call the Claude Code CLI. They are optional for ingest,
  browsing, and manual editing.
- `paper-review export-draft <slug>` and the Publish action write a draft to
  the configured vault path; actual publication is a separate operation.

## Data and source of truth

- The service root is the source checkout, or `PAPER_REVIEWS_ROOT` when set.
- Library items live in `papers/<status>/<slug>/`; status folders are
  `to_read`, `in_progress`, `review_done`, `exported`, and `archived`.
- `workbench.md` is the editable review and sync document. Source text, metadata,
  figures, optional PDF, and generated report files sit beside it.
- Workbench edits through the local server keep recent snapshots in each item's
  `.history/` directory before replacing the file.
- Data folders and runtime state are gitignored. Tests use temporary roots;
  never run migration or write-path tests against a personal library.

## Skills and type dispatch

The source of truth for prompts is `skills/`. `paper-ingest` prepares the source,
the matching `*-review` skill supplies the content-specific rubric, and
`paper-publish` converts the workbench to a draft. The shared review engine is
in `src/paper_review/_paper_reader/references/review-engine.md`.

The frontmatter `content_type` chooses the review skill and the Analyze prompts
for section explanations, the prelude, and final reports. Missing or unsupported
values are treated as `paper` for compatibility. Blog/article prompts follow the
source's claims, examples, and evidence; they do not invent academic sections,
experiments, or citations. When classification is uncertain, prefer an explicit
override; do not silently send a technical post through the academic paper rubric.

## Local app and network boundary

- The service binds to loopback by default. LAN access is an explicit setting
  used for a user's own phone; the pretty local URL remains loopback-only.
- The macOS app is a Dock app. The library, review files, and Claude sessions
  remain on the user's machine unless the user invokes an external integration.
- The optional mobile app has one manually managed Vercel Blob slot. Push
  replaces the slot; mobile edits use revisions; pull updates the local
  workbench. Blob objects are public, so the token protects API operations but
  does not make stored content private. Do not upload sensitive material.
- Paper recommendations quote private work notes. They are stored in
  `~/Library/Application Support/paper-review/recommend/`, served to this Mac
  only, and never copied into a workbench or the mobile slot.
- Do not put personal files or data in company infrastructure. Never commit
  credentials, local writing samples, or personal-only illustrations.

## Change and verification contract

- Preserve existing workbench content before replacing it; write files through a
  same-directory temporary file and atomic replace when practical.
- Treat values returned by remote services as untrusted at filesystem
  boundaries. Resolve paths and prove they remain inside the configured library.
- Bound user uploads and show a clear size limit before transfer.
- UI changes must work with keyboard focus and narrow/short viewports. A fixed
  height shell must account for any toolbar height change.
- Run focused tests for the changed path, then the full Python suite for broad
  changes. Check JavaScript syntax when editing static scripts. Record any
  visual checks that could not be performed.
- Record durable findings and user feedback in
  [`docs/DEVELOPMENT_NOTES.md`](docs/DEVELOPMENT_NOTES.md), not `dev/` scratch
  files (which are gitignored).

## Main code map

| Path | Responsibility |
|---|---|
| `src/paper_review/cli.py` | CLI and ingest orchestration |
| `src/paper_review/library.py` | Library paths and status moves |
| `src/paper_review/server/app.py` | FastAPI routes and page rendering |
| `src/paper_review/server/{ingest,save,analyze,chat}.py` | Source intake and review jobs |
| `src/paper_review/server/templates/` + `static/` | Gallery, detail, and settings UI |
| `src/paper_review/recommend.py` | Weekly recommendations: collect, select, store, schedule |
| `src/paper_review/remote.py`, `remote/` | Optional mobile sync client and Vercel app |
| `src/paper_review/publish/` | Workbench to publish-draft transform |
| `skills/` | Ingest, review, and publish prompts |
| `tests/` | Python regression suite |
