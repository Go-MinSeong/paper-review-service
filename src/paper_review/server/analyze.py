"""POST /paper/<slug>/analyze — background batch analysis of unfinished sections.

For each not-yet-done section in workbench.md, spawn a headless claude with
cwd = paper folder, asking it to translate that section inline (no subagent
dispatch — keeps turn count low) and update workbench.md via Edit tool.

Progress is exposed via GET /paper/<slug>/analyze/status (polling).
Cancellation is responsive — we poll cancel_event on every readline iteration.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel

from paper_review import svglint

Status = Literal["idle", "running", "done", "error", "cancelled"]


@dataclass
class AnalysisJob:
    job_id: str
    slug: str
    status: Status = "idle"
    phase: str = "sections"  # "sections" → "report" (same job, one progress UI)
    total: int = 0
    current: int = 0
    current_heading: str = ""
    log: list[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    last_text_preview: str = ""
    failed_sections: list[str] = field(default_factory=list)
    blocker: Optional[dict] = None  # a stop-everything cause + how to fix it
    succeeded_sections: list[str] = field(default_factory=list)


_jobs: dict[str, AnalysisJob] = {}


def _content_type(paper_dir: Path) -> str:
    """Read the document type from workbench frontmatter; legacy folders are papers."""
    try:
        text = (paper_dir / "workbench.md").read_text(encoding="utf-8")
    except OSError:
        return "paper"
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end > 0:
            for line in text[4:end].splitlines():
                if line.startswith("content_type:"):
                    value = line.split(":", 1)[1].strip().strip("'\"").lower()
                    return value if value in {"paper", "blog", "article"} else "paper"
    return "paper"


class AnalyzeBody(BaseModel):
    model: str | None = None
    max_sections: int | None = None
    timeout_per_section: int = 360
    only_sections: list[str] | None = None  # if set, analyze only these (retry mode)


async def start_analysis(slug: str, paper_dir: Path, body: AnalyzeBody) -> dict:
    existing = _jobs.get(slug)
    if existing and existing.status == "running":
        return {"job_id": existing.job_id, "already_running": True}
    job = AnalysisJob(job_id=uuid.uuid4().hex[:12], slug=slug)
    _jobs[slug] = job
    asyncio.create_task(_run_analysis(job, paper_dir, body))
    return {"job_id": job.job_id, "already_running": False}


def get_status(slug: str) -> dict:
    job = _jobs.get(slug)
    if not job:
        return {
            "status": "idle",
            "phase": "sections",
            "current": 0,
            "total": 0,
            "log_tail": [],
        }
    return _serialize(job)


def cancel(slug: str) -> dict:
    job = _jobs.get(slug)
    if not job or job.status != "running":
        raise HTTPException(404, "no running job")
    job.cancel_event.set()
    job.log.append("⏹ 취소 요청")
    return {"ok": True}


def _section_blocks(text: str) -> dict:
    """Map each '### ' section heading → its full block markdown (within the
    '## 섹션별 리뷰' region)."""
    m = re.search(
        r"^##\s+섹션별 리뷰\s*\n(.+?)(?=^##\s|\Z)", text, flags=re.DOTALL | re.MULTILINE
    )
    body = m.group(1) if m else text
    blocks: dict = {}
    for chunk in re.split(r"(?=^###\s)", body, flags=re.MULTILINE):
        c = chunk.strip()
        hm = re.match(r"^###\s+(.+?)\s*$", c, flags=re.MULTILINE)
        if hm:
            blocks[hm.group(1).strip()] = c
    return blocks


def _snapshot_baseline(paper_dir: Path, headings: list[str]) -> None:
    """Store the Claude-authored text of the given sections (right after
    analyze fills them) so the UI can later word-diff user edits against it.
    Best-effort — never raises."""
    try:
        wb = paper_dir / "workbench.md"
        if not wb.exists():
            return
        blocks = _section_blocks(wb.read_text())
        bpath = paper_dir / ".baseline.json"
        try:
            base = json.loads(bpath.read_text())
        except Exception:
            base = {}
        for h in headings:
            if h in blocks:
                base[h] = blocks[h]
        bpath.write_text(json.dumps(base, ensure_ascii=False))
    except Exception:
        pass


async def _run_analysis(job: AnalysisJob, paper_dir: Path, body: AnalyzeBody) -> None:
    job.status = "running"
    job.log.append(f"분석 시작: {job.slug}")

    wb = paper_dir / "workbench.md"
    if not wb.exists():
        job.status = "error"
        job.error = "workbench.md missing"
        job.finished_at = time.time()
        return

    try:
        wb_text = wb.read_text()

        # Step 0: auto-fill prereqs + contributions if still empty.
        # Skip when the user asked for specific section(s) only (single-section run).
        # Track whether a claude call has been made this run — the first one must
        # start a fresh session (no --continue), else a session-less folder fails.
        made_call = False
        needs_prelude = _needs_prelude(wb_text) and not body.only_sections
        if needs_prelude and not job.cancel_event.is_set():
            job.log.append("━━ [pre] 사전지식 카드 + 핵심 contribution + TL;DR 생성")
            await _generate_prelude(
                paper_dir, body.model, body.timeout_per_section, job, cont=False
            )
            made_call = True
            if job.blocker:  # nothing downstream can succeed either
                job.error = job.blocker["title"]
                job.status = "error"
                job.finished_at = time.time()
                return
            wb_text = wb.read_text()  # reload after edit

        sections_with_range = _parse_unfinished_sections(paper_dir, wb_text)
        if body.only_sections:
            wanted = set(body.only_sections)
            sections_with_range = [
                (h, r) for h, r in sections_with_range if h in wanted
            ]
        if body.max_sections:
            sections_with_range = sections_with_range[: body.max_sections]
        job.total = len(sections_with_range)
        job.log.append(f"미진행 섹션 {job.total}개")
        if not sections_with_range:
            job.log.append("이미 모든 섹션이 완료됨")
            # Nothing new to explain, but the Summary may still be missing.
            if not (paper_dir / "report.html").exists():
                await _report_step(job, paper_dir, body.model)
            job.status = "cancelled" if job.cancel_event.is_set() else "done"
            return

        for i, (sec_heading, line_range) in enumerate(sections_with_range):
            if job.cancel_event.is_set():
                job.status = "cancelled"
                break
            job.current = i + 1
            job.current_heading = sec_heading
            job.last_text_preview = ""
            job.log.append(f"━━ [{i+1}/{job.total}] {sec_heading} {line_range or ''}")
            ok = await _analyze_one_section(
                paper_dir,
                sec_heading,
                line_range,
                body.model,
                body.timeout_per_section,
                job,
                cont=made_call,
            )
            made_call = True
            if ok:
                job.succeeded_sections.append(sec_heading)
                # The paper's own figures belong in the section that references
                # them; inserting them here means the reviewer never has to go
                # find them one at a time. Placement is data, not judgement —
                # see figplace. Runs before the baseline snapshot, so the images
                # count as Claude's output and not as a user edit.
                try:
                    from ..figplace import place as _place_figs

                    n_figs = _place_figs(paper_dir, sec_heading)
                    if n_figs:
                        job.log.append(f"   ↳ 그림 {n_figs}장 삽입")
                except Exception as e:  # never fail a section over a figure
                    job.log.append(f"   ↳ 그림 삽입 건너뜀: {e}")
            else:
                if not job.cancel_event.is_set():
                    job.failed_sections.append(sec_heading)
                    if job.blocker:
                        left = job.total - job.current
                        job.log.append(
                            f"   ⛔ 중단 — 남은 {left}개 섹션도 같은 이유로 실패합니다"
                        )
                        job.error = job.blocker["title"]
                        job.status = "error"
                        break
                    job.log.append(f"   ⚠ 실패 — 다음으로 진행")

        # Snapshot the Claude baseline for sections filled this run (edit-diff)
        if job.succeeded_sections:
            _snapshot_baseline(paper_dir, job.succeeded_sections)

        if job.status == "running":
            job.log.append("✓ 섹션 해설 완료")
            # Detail (sections) and Summary (report) are built by the same run:
            # a report from before this analyze describes fewer sections, so
            # leaving the old one is always wrong.
            if job.succeeded_sections:
                await _report_step(job, paper_dir, body.model)
            job.status = "cancelled" if job.cancel_event.is_set() else "done"
            job.log.append("✓ 완료" if job.status == "done" else "⏹ 취소됨")
    except Exception as e:
        job.status = "error"
        job.error = str(e)
        job.log.append(f"✗ {e}")
    finally:
        job.finished_at = time.time()


async def _report_step(job: AnalysisJob, paper_dir: Path, model: Optional[str]) -> None:
    """Build the Summary report as the closing phase of the job, so its progress
    shows in the same toast/log as the sections. A failure here doesn't fail the
    analyze — the sections are already written."""
    if job.cancel_event.is_set():
        return
    job.phase = "report"
    job.current_heading = "구조화 리포트 (Summary)"
    job.log.append("━━ [report] Summary 리포트 생성")
    try:
        res = await generate_report(paper_dir, model, job=job)
    except Exception as e:
        job.log.append(f"   ⚠ 리포트 실패: {e}")
        return
    if not res.get("ok") and not job.cancel_event.is_set():
        job.log.append(f"   ⚠ 리포트 실패: {res.get('error') or res.get('code')}")


async def start_report(slug: str, paper_dir: Path, model: Optional[str]) -> dict:
    """Report-only run, as a job — the request returns immediately and the UI
    follows it through /analyze/status (generation takes minutes)."""
    existing = _jobs.get(slug)
    if existing and existing.status == "running":
        return {"job_id": existing.job_id, "already_running": True}
    job = AnalysisJob(job_id=uuid.uuid4().hex[:12], slug=slug, status="running")
    _jobs[slug] = job

    async def _run() -> None:
        try:
            await _report_step(job, paper_dir, model)
            job.status = "cancelled" if job.cancel_event.is_set() else "done"
        except Exception as e:
            job.status = "error"
            job.error = str(e)
        finally:
            job.finished_at = time.time()

    asyncio.create_task(_run())
    return {"job_id": job.job_id, "already_running": False}


async def _analyze_one_section(
    paper_dir: Path,
    heading: str,
    line_range: str,
    model: Optional[str],
    timeout: int,
    job: AnalysisJob,
    cont: bool = True,
) -> bool:
    """Spawn one claude -p call and stream-watch its progress. `cont` controls
    --continue: the FIRST claude call of an analyze run must start a fresh
    session (a freshly-ingested folder has none, and `--continue` then errors —
    which used to silently fail every section)."""

    prompt = _build_section_prompt(heading, line_range, paper_dir)
    system_ctx = (
        f"You are inside {paper_dir}, a paper-review workspace. "
        "Auto-analysis mode — do not wait for user input. Use Edit tool freely on "
        "workbench.md. Output minimal chat — the user is reading a progress bar, "
        "not your prose. When you are completely done with the section, reply with "
        "exactly one short line: '✓ done'."
    )

    cmd = ["claude", "-p", prompt]
    if cont:
        cmd += ["--continue"]
    cmd += [
        "--append-system-prompt",
        system_ctx,
        "--output-format",
        "stream-json",
        "--include-partial-messages",
        "--verbose",
        "--max-turns",
        "20",
        "--permission-mode",
        "acceptEdits",
    ]
    if model:
        cmd += ["--model", model]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        limit=16 * 1024 * 1024,
        cwd=str(paper_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    start = time.time()
    try:
        assert proc.stdout is not None
        while True:
            if job.cancel_event.is_set():
                job.log.append("   ⏹ killing claude…")
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2)
                except asyncio.TimeoutError:
                    proc.kill()
                return False

            if time.time() - start > timeout:
                job.log.append(f"   ⏱ timeout ({timeout}s) — killing")
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2)
                except asyncio.TimeoutError:
                    proc.kill()
                return False

            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if not line:
                break
            _consume_stream_line(line, job)

        await proc.wait()
        if proc.returncode != 0:
            err_bytes = await proc.stderr.read() if proc.stderr else b""
            err = err_bytes.decode("utf-8", "replace")[-400:]
            job.log.append(f"   ✗ exit {proc.returncode}: {err}")
            _detect_blocker(err + "\n" + "\n".join(job.log[-12:]), job)
            return False
        job.log.append("   ✓ section done")
        return True
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()


async def generate_questions(
    paper_dir: Path, model: Optional[str], timeout: int = 240
) -> dict:
    """On-demand: generate probing Q&A questions for the already-analyzed sections."""
    slug = paper_dir.name
    prompt = f"""Generate probing review questions for this paper's ## Q&A section.

Steps:
1. Read workbench.md. Look at the '## 섹션별 리뷰' sections that are already
   filled (they have 요약 / Claude 1차 번역). Skip '_(미진행 …)_' sections.
2. For each filled section, write 1-2 sharp probing questions a careful reviewer
   would ask (challenge an assumption, a missing baseline, an alternative
   explanation, a generalization limit). Korean.
3. Edit the '## Q&A' section of workbench.md: replace the placeholder
   '_(분석 중 Claude가 제기한 질문이 여기에 모입니다...)_' (or append if already
   has content) with, per section:

   ### Q from §{{heading}}
   1. <question>
   2. <question if relevant>

   _답변:_

4. Touch ONLY the ## Q&A section. Do not modify 섹션별 리뷰 / TL;DR / Wrap-up.
5. Reply EXACTLY: '✓ questions done'."""

    system_ctx = (
        f"You are inside {paper_dir}, paper-review workspace. Generate Q&A questions "
        "only. Use the Edit tool on workbench.md. Output minimal chat."
    )
    cmd = [
        "claude",
        "-p",
        prompt,
        "--continue",
        "--append-system-prompt",
        system_ctx,
        "--output-format",
        "stream-json",
        "--verbose",
        "--max-turns",
        "15",
        "--permission-mode",
        "acceptEdits",
    ]
    if model:
        cmd += ["--model", model]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        limit=16 * 1024 * 1024,
        cwd=str(paper_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    start = time.time()
    try:
        assert proc.stdout is not None
        while True:
            if time.time() - start > timeout:
                proc.terminate()
                return {"ok": False, "error": "timeout"}
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if not line:
                break
        await proc.wait()
        return {"ok": proc.returncode == 0, "code": proc.returncode}
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()


# NOTE: pipeline auto-generation was archived in 2.6.0 (the structured report
# covers that need). Existing ```pipeline blocks still render and export.
_REPORT_TEMPLATE = (
    Path(__file__).resolve().parent.parent
    / "_paper_reader"
    / "references"
    / "report_template.html"
)


def _figure_index_hint(paper_dir: Path) -> str:
    """Compact 'id — caption' list so the report can reference real figures
    without the model reading the (huge, base64) figures.json."""
    files = sorted(paper_dir.glob("*_figures.json"))
    if not files:
        return "(no extracted figures)"
    try:
        data = json.loads(files[0].read_text())
    except Exception:
        return "(no extracted figures)"
    items = data if isinstance(data, list) else data.get("figures", [])
    # Split by what can actually be served as an image. Tables are extracted as
    # HTML, so /fig/<id> has no bytes for them — a report that referenced one
    # with <img> rendered a broken image where the table should be.
    images, tables = [], []
    for f in items:
        if not isinstance(f, dict) or not f.get("id"):
            continue
        cap = (f.get("caption_en") or f.get("label") or "").strip()[:110]
        (images if f.get("data_uri") else tables).append(f"- {f['id']}: {cap}")
    out = []
    if images:
        out.append("IMAGES (usable with <img>):\n" + "\n".join(images))
    if tables:
        out.append(
            "TABLES — extracted as HTML, NOT images. Never reference these with\n"
            "<img>; write the numbers out as a <table> instead (the values are in\n"
            "the workbench and the source text):\n" + "\n".join(tables)
        )
    return "\n\n".join(out) or "(no extracted figures)"


def _requests_hint(paper_dir: Path) -> str:
    """Materials line for changes the reviewer asked for in the Summary chat.

    That chat is discussion only — it never edits the report — so the requests
    reach the report here, when the user regenerates."""
    req = paper_dir / "report-requests.md"
    if not req.exists() or not req.read_text(encoding="utf-8").strip():
        return ""
    return (
        "\n2b. report-requests.md — changes the reviewer asked for while discussing "
        "the previous report. APPLY EVERY REQUEST. Where a request conflicts with "
        "the template's defaults, the request wins; where it conflicts with the "
        "review or the paper, follow the review and say so in a callout."
    )


def _archive_requests(paper_dir: Path, applied: str) -> None:
    """Move the requests this rebuild applied into .history — and only those.

    `applied` is the file as the rebuild read it. A request sent from the chat
    while the rebuild was running was never shown to it, so it stays in the file
    for the next regeneration instead of being archived unapplied."""
    req = paper_dir / "report-requests.md"
    if not applied or not req.exists():
        return
    hist = paper_dir / ".history"
    hist.mkdir(exist_ok=True)
    (hist / f"report-requests-{int(time.time())}.md").write_text(
        applied, encoding="utf-8"
    )
    now = req.read_text(encoding="utf-8")
    rest = now[len(applied) :] if now.startswith(applied) else now
    if rest.strip():
        req.write_text(rest.lstrip("\n"), encoding="utf-8")
    else:
        req.unlink()


async def generate_report(
    paper_dir: Path,
    model: Optional[str],
    # a plain report measured 641s; one with Summary-chat requests adding
    # diagrams was killed at 900s while still writing its sections
    timeout: int = 1800,
    job: Optional[AnalysisJob] = None,
) -> dict:
    """On-demand: build the structured single-file report (report.html) from the
    finished review — the '최종 정리' step of the team review guide."""
    slug = paper_dir.name
    content_type = _content_type(paper_dir)
    source_label = {"paper": "paper", "blog": "blog post", "article": "web article"}[
        content_type
    ]
    type_guidance = (
        "This is a scholarly paper. Preserve the paper-specific section structure, "
        "evidence rules, and follow-up research instructions below."
        if content_type == "paper"
        else f"""This is a {source_label}, not a scholarly paper. Treat the source itself
as the primary evidence. Structure the report around its actual thesis, claims,
examples, technical explanations, and cited evidence. Discuss experiments,
methods, datasets, limitations, or follow-up papers only if relevant and present;
never invent academic sections, metrics, venue details, or citations. Assess the
strength and gaps of the author's evidence, separate author statements from your
own inference, and identify practical implications where supported. Keep the
template's seven navigation anchors, but use these headings:
00 요약 → 01 핵심 주장 → 02 맥락과 근거 → 03 기술·사례 분석 →
04 근거와 반론 → 05 한계와 검토 → 06 적용 및 후속 질문. The paper-only instructions below
apply only where they fit the source and must not turn this {source_label} into
an academic paper review."""
    )
    report_sections = (
        "00 TL;DR → 01 개념 → 02 배경 → 03 방법론 → 04 실험 → 05 한계 → 06 후속 연구"
        if content_type == "paper"
        else "00 요약 → 01 핵심 주장 → 02 맥락과 근거 → 03 기술·사례 분석 → 04 근거와 반론 → 05 한계와 검토 → 06 적용 및 후속 질문"
    )
    req_file = paper_dir / "report-requests.md"
    applied_requests = req_file.read_text(encoding="utf-8") if req_file.exists() else ""
    prompt = f"""Create the FINAL structured review report for this {source_label} as a single
self-contained HTML file at report.html (in the current directory).

CONTENT TYPE: {content_type}. {type_guidance}

Materials (read in this order):
1. {_REPORT_TEMPLATE} — the HTML template. Copy its <style> and component
   vocabulary EXACTLY (hero, card-grid, stats-row/stat-box, timeline,
   result-bar, table + highlight-row, callout / warn / success,
   details/summary, diagram-wrap SVG, paper-fig, limit-list, sticky nav).
   COLOURS: keep the template's light default and its dark block. If you add
   or rename a colour variable, define it in BOTH blocks — a light block that
   redefines the background but not the text colours leaves pale text on white.
   Every text colour must reach 4.5:1 contrast on its own background in both
   themes; never set text colour to a tint of the background.
2. workbench.md — the finished review. This is the PRIMARY source: it contains
   the reviewer's own notes (내 정리), Q&A, Reader's Notes. WEAVE those
   insights into the matching sections — the report must reflect the review
   conversation, not just re-summarize the paper.{_requests_hint(paper_dir)}
3. {slug}_source.txt — the original {source_label}, for details the workbench lacks.

Structure (exactly these sections, sticky-nav anchored):
{report_sections}

Content rules:
- Korean prose; technical terms stay English (KV cache, draft model, …).
- Hero: venue/arXiv tag, title with <span> keyword highlight, 3–4 hero-meta
  key numbers taken from the paper.
- 01 개념: prerequisite concepts (사전지식 카드 as base); fold deep-dives into
  details/summary toggles.
- 02 배경: prior-work flow as a timeline.
- 03 방법론: equations with symbol definitions and concrete numbers (model /
  data sizes, hyperparameters). Write math as plain HTML (italic vars,
  <sub>/<sup>) — NO external math libraries. Draw the core mechanism as an
  inline SVG inside diagram-wrap using the CSS variable colors.
- DIAGRAM GEOMETRY (the SVG is checked automatically once written): one main
  path, at most 12 boxes, side branches leave the nearest main-path box. Size
  every box to its longest line — per character ≈0.56em Latin, ≈0.64em
  digits/capitals, ≈0.9em Hangul at the font-size used — plus 12px padding a
  side; text never crosses a box edge or the viewBox. Labels never overlap:
  stacked lines sit at least 1.2× their font-size apart. Every arrow ends on a
  box, a line, or the label it points at. Route connectors around unrelated
  boxes, and put an edge label beside its line, not on it. Enlarge the viewBox
  rather than cramming; use only translate() transforms.
- 04 실험: each key result as "무엇을 보여주는 실험 → 결과 → 해석"; use
  result-bar or table (this paper's row = highlight-row) + stat-box for
  headline numbers; success callout for the key takeaway.
- SCOPE DISCIPLINE (every section): distinguish what the PAPER claims/compares
  from general-knowledge inference — mark the latter explicitly (e.g. a warn
  callout "논문 밖 일반론"). If something isn't in the paper, say
  "논문에 명시되지 않음".
- 05 한계: limit-list items, each tagged (논문 명시) with ⚠️ or
  (리뷰 중 발견) with 🔍 — mine 리뷰 중 발견 from the workbench's Reader's
  Notes / 내 정리 / Q&A.
- 06 후속 연구: use WebSearch to find real follow-up papers (cite arXiv IDs,
  2025–2026 preferred). If search fails, keep the section but say the search
  could not be completed.
- Paper figures: reference them as <img class="paper-fig" src="/paper/{slug}/fig/<id>">
  (the report is served same-origin, so these URLs work). ONLY ids listed under
  IMAGES below have image bytes — pointing <img> at a table id renders a broken
  image. Available:

{_figure_index_hint(paper_dir)}

  Pick only genuinely useful ones, each with a paper-fig-caption in Korean.
- Title the page "{slug} — 리뷰 리포트". No external JS; fonts/CSS from the
  template only.

Write report.html with the Write tool. If it is too long for one Write, write
it in parts (skeleton first, then Edit each section in) — but do not reply
until every section is filled: an unfinished file is discarded.

THEN write a second file report.md: the same report as VELOG-COMPATIBLE
markdown (it gets published as a standalone summary post later):
- Same section order ({report_sections}) as `##` headings; NO frontmatter,
  NO <style>/<script>, NO html layout divs.
- Degrade visual components: hero numbers → a `**핵심 수치**` bullet list;
  timeline → bullets "**연도** — 제목: 설명"; result-bar/stat-box → markdown
  tables (bold this paper's row); callouts → `> **…:** ` blockquotes;
  details/summary → plain subsections; SVG diagrams → omit.
- Paper figures: keep the SAME `![caption](/paper/{slug}/fig/<id>)` refs (the
  publish pipeline materializes them); math as $…$ (velog renders KaTeX).
- Keep the scope-discipline markings and the ⚠️/🔍 limitation split.

Then reply EXACTLY '✓ report done'."""

    system_ctx = (
        f"You are inside {paper_dir}, a {source_label}-review workspace. Build the final "
        "review report. Use Read/WebSearch to gather, then Write report.html "
        "and report.md. Output minimal chat."
    )
    cmd = [
        "claude",
        "-p",
        prompt,
        # no --continue: the report is self-contained (reads its own materials),
        # and a fresh session works even in folders without a prior claude run.
        "--append-system-prompt",
        system_ctx,
        "--output-format",
        "stream-json",
        "--verbose",
        "--max-turns",
        "40",
        "--permission-mode",
        "acceptEdits",
        "--allowedTools",
        "WebSearch",
    ]
    if model:
        cmd += ["--model", model]

    report = paper_dir / "report.html"
    # Claude writes in place, so a run that dies mid-way (timeout, or a skeleton
    # whose sections were never edited in) used to replace the last good report
    # with a broken one. Keep the old bytes until the new file proves complete.
    kept = {
        p.name: p.read_bytes() for p in (report, paper_dir / "report.md") if p.exists()
    }
    # A regeneration starts with a report.html already there, so "the file
    # exists" proves nothing — the run only counts if the file actually moved.
    before = report.stat().st_mtime if report.exists() else 0
    stop, code, err, session_id = await _stream_claude(cmd, paper_dir, job, timeout)
    created = not stop and report.exists() and report.stat().st_mtime > before
    complete = created and _report_complete(report.read_text(encoding="utf-8"))
    if stop:
        err = stop
    elif code != 0 and err:
        err = err[-500:]
        if job:
            _detect_blocker(err + chr(10) + chr(10).join(job.log[-12:]), job)
    elif code == 0 and not created:
        err = "claude finished without writing report.html"
    elif code == 0 and not complete:
        err = "report.html was left unfinished (sections missing)"
    ok = not stop and code == 0 and complete
    if not ok:
        if _roll_back_report(paper_dir, kept) and job:
            job.log.append("   ↩ 미완성 리포트는 .history로 옮기고 이전 리포트를 유지")
        return {"ok": False, "code": code, "created": created, "error": err or None}
    if job:
        job.log.append("   ✓ report done")
    _archive_requests(paper_dir, applied_requests)  # applied — don't apply them again
    await _repair_diagrams(paper_dir, session_id, model, job)
    return {"ok": True, "code": code, "created": created, "error": None}


def _report_complete(html: str) -> bool:
    """Every sticky-nav anchor has its section. A report written as a skeleton
    first and filled by later edits has the nav long before the sections."""
    return all(
        re.search(rf"""id=["']{re.escape(t)}["']""", html)
        for t in re.findall(r'href="#([^"]+)"', html)
    )


def _roll_back_report(paper_dir: Path, kept: dict) -> bool:
    """Move what a failed run left behind into .history and put back the files
    that were there before. Returns whether anything had changed."""
    hist = paper_dir / ".history"
    stamp = int(time.time())
    changed = False
    for name in ("report.html", "report.md"):
        p = paper_dir / name
        if p.exists() and p.read_bytes() != kept.get(name):
            hist.mkdir(exist_ok=True)
            p.rename(hist / f"failed-{stamp}-{name}")
            changed = True
        if name in kept and not p.exists():
            p.write_bytes(kept[name])
    return changed


_REPAIR_PROMPT = """The diagram check found geometry problems in the inline SVG
diagrams of report.html ("diagram N" is the N-th <svg> in the file; coordinates
are SVG user units):

{diags}

Fix ONLY these, with the Edit tool: resize the box to fit its text, move labels
apart or shorten them without losing meaning, end the arrow on what it points
at, or route the line around the box. If the diagram runs out of room, enlarge
its viewBox. Change nothing else in report.html and do not touch report.md.
Then reply EXACTLY '✓ fixed'."""


async def _repair_diagrams(
    paper_dir: Path,
    session_id: str,
    model: Optional[str],
    job: Optional[AnalysisJob],
    rounds: int = 2,
) -> None:
    """archify's validate → repair loop, for the hand-drawn report SVGs: resume
    the report session with the diagnostics, keep an edit only if it lowers the
    count, and stop at the first round that doesn't."""
    log = job.log.append if job else (lambda _m: None)
    report = paper_dir / "report.html"
    found = svglint.lint_report(report.read_text(encoding="utf-8"))
    if not found:
        return
    log(f"   ◇ 다이어그램 점검: {len(found)}건 — 수정 요청")
    for _ in range(rounds if session_id else 0):
        previous = report.read_text(encoding="utf-8")
        cmd = [
            "claude",
            "-p",
            _REPAIR_PROMPT.format(diags="\n".join(f"- {d}" for d in found)),
            "--resume",
            session_id,
            "--output-format",
            "stream-json",
            "--verbose",
            "--max-turns",
            "15",
            "--permission-mode",
            "acceptEdits",
            "--disallowedTools",
            "Write",
            "WebSearch",
        ]
        if model:
            cmd += ["--model", model]
        stop, code, _err, _sid = await _stream_claude(cmd, paper_dir, job, 300)
        now = svglint.lint_report(report.read_text(encoding="utf-8"))
        if stop or code != 0 or len(now) >= len(found):
            report.write_text(previous, encoding="utf-8")
            log(f"   ◇ 다이어그램 수정 효과 없음 — 이전 버전 유지")
            break
        log(f"   ◇ 다이어그램 수정: {len(found)} → {len(now)}건")
        found = now
        if not found:
            return
    for d in found[:5]:
        log(f"   ◇ 남은 문제: {d}")


async def _stream_claude(
    cmd: list[str], cwd: Path, job: Optional[AnalysisJob], timeout: int
) -> tuple[Optional[str], Optional[int], str, str]:
    """Run claude, feeding its stream into the job log.
    Returns (stop, returncode, stderr, session_id); stop is "cancelled" or
    "timeout" when the run was killed."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        limit=16 * 1024 * 1024,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    start = time.time()
    session_id = ""
    try:
        assert proc.stdout is not None
        while True:
            if job and job.cancel_event.is_set():
                job.log.append("   ⏹ killing claude…")
                proc.terminate()
                return "cancelled", None, "", session_id
            if time.time() - start > timeout:
                if job:
                    job.log.append(f"   ⏱ timeout ({timeout}s) — killing")
                proc.terminate()
                return "timeout", None, "", session_id
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if not line:
                break
            if not session_id and b'"session_id"' in line:
                try:
                    session_id = json.loads(line).get("session_id") or ""
                except ValueError:
                    pass
            if job:
                _consume_stream_line(line, job)
        await proc.wait()
        err = ""
        if proc.returncode != 0 and proc.stderr:
            err = (await proc.stderr.read()).decode("utf-8", "replace")
        return None, proc.returncode, err, session_id
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()


def _build_section_prompt(heading: str, line_range: str, paper_dir: Path) -> str:
    slug = paper_dir.name
    content_type = _content_type(paper_dir)
    section_kind = {
        "paper": "paper section",
        "blog": "blog section",
        "article": "web article section",
    }[content_type]
    range_hint = (
        f"It corresponds to lines {line_range} of {slug}_source.txt."
        if line_range
        else ""
    )
    return f"""Explain {section_kind} {heading!r} in Korean INLINE (no subagent dispatch).

CONTENT TYPE: {content_type}. Preserve what this section actually contains. For
blog/article content, explain the author's argument, examples, technical details,
and evidence quality; do not assume academic paper conventions or add unstated
methods, experiments, results, or limitations. Keep source claims distinct from
reviewer inference. The academic method/experiment guidance below applies only
when the source has those elements.

{range_hint}

Steps:
1. Read the section text from {slug}_source.txt using the indicated line range.
   If the section exceeds 8000 chars of source text, split into 2-3 conceptual
   chunks and process each (still inline, no subagent).

2. In workbench.md, locate the H3 heading "### {heading}". Replace its current
   placeholder (which says _(미진행 — `/next-section` 로 진행)_) with this EXACT
   formatted block (keep the <!-- section_id ... --> comment line intact):

   **원문 발췌** (lines {line_range})
   > <1-2 representative sentences in English from the section>

   **핵심 해설**
   <ONE self-contained Korean explanation of the section — the reader should get
    everything from this single block (no separate summary to read first).
    - Follow the source's order so it maps onto the original, but WRITE, don't
      transliterate: compress filler/repetition, drop citation boilerplate, and
      keep every substantive claim, number, symbol definition, and comparison.
      Aim for roughly 50-70% the length of a literal translation.
    - Open with one bold sentence stating what this section establishes, then
      the details as paragraphs (use short bullets only for genuine enumerations).
    - Bold the load-bearing phrases so a re-read can skim them.
    - Preserve $...$ math verbatim; key terms in English with "한글(English)" on
      first occurrence (see the review skill's translation-guide).
    - Method sections: include symbol definitions and concrete numbers (model /
      data sizes, hyperparameters) when stated.
    - Experiment sections: structure as "무엇을 보여주는 실험인지 → 결과 → 해석".>

   **Claude Reader's Notes**
   <1 short callout: intuition / historical context / implementation note /
    unstated assumption. 200-400자. Skip if no genuine insight.
    SCOPE DISCIPLINE: keep the paper's claims separate from your own inference —
    mark general-knowledge reasoning as such (e.g. "…는 논문 밖 일반론"), and if
    something the note relies on isn't in the paper, say "논문에 명시되지 않음".>

3. Preserve the <!-- section_id ... --> comment in the section header. Do not
   touch the ## Q&A section or any other section.

4. After the edit, reply with EXACTLY: '✓ done'. Nothing else.

Do NOT generate questions — Q&A is created on demand by a separate button."""


def _needs_prelude(workbench_md: str) -> bool:
    """True if TL;DR / contributions / prereqs are still placeholder-only."""
    # TL;DR placeholder: 비어있음 marker
    tldr_unfilled = "아직 비어있음" in workbench_md
    # contrib placeholder: "1. \n2. \n3. " (empty numbered items)
    contrib_unfilled = bool(
        re.search(r"## 핵심 contribution[\s\S]*?\n1\. \n2\. \n3\. ", workbench_md)
    )
    # prereqs placeholder
    prereqs_unfilled = "ingest는 사전지식 카드를 미리 만들지 않음" in workbench_md
    return tldr_unfilled or contrib_unfilled or prereqs_unfilled


async def _generate_prelude(
    paper_dir: Path,
    model: Optional[str],
    timeout: int,
    job: AnalysisJob,
    cont: bool = True,
) -> None:
    """One-shot generation of TL;DR + contributions + prereqs."""
    slug = paper_dir.name
    content_type = _content_type(paper_dir)
    prelude_label = (
        "paper"
        if content_type == "paper"
        else ("blog post" if content_type == "blog" else "web article")
    )
    prelude_guidance = (
        "Describe the paper's contributions and headline results as specified below."
        if content_type == "paper"
        else f"""For this {prelude_label}, summarize the author's purpose and central
claims in TL;DR. In 핵심 contribution, list three concrete ideas, explanations,
or useful takeaways actually present in the source; do not imply peer review,
novel research contributions, or experimental results without evidence. In
사전지식 카드, explain concepts needed to follow the source, not paper-specific
academic prerequisites."""
    )
    source_reading = (
        f"Read {slug}_source.txt lines 1-200 to understand the paper's abstract,\n"
        "   introduction, and stated contributions. Read more if needed but stay efficient."
        if content_type == "paper"
        else f"Read {slug}_source.txt lines 1-200 to understand the author's purpose,\n"
        "   central claims, examples, and evidence. Read more if needed but stay efficient."
    )
    tldr_description = (
        "describing what the paper does, what's novel, and headline results. Keep"
        if content_type == "paper"
        else "describing the author's purpose, main claims, and useful takeaways. Keep"
    )
    concept_examples = (
        "Pick external concepts a reader needs to know BEFORE reading this paper (e.g.,\n"
        "   for SAM 3: DETR, promptable segmentation, SAM 2, presence head, multimodal\n"
        "   LLM, etc.). NOT internal concepts the paper defines."
        if content_type == "paper"
        else "Pick concepts a reader needs to understand this source. Avoid concepts\n"
        "   that the source itself already explains."
    )
    takeaway_instruction = (
        "Each one sentence. Be specific (mention dataset names, numbers, mechanisms)."
        if content_type == "paper"
        else "Each one sentence. List source-grounded ideas, explanations, or useful takeaways."
    )
    prompt = f"""Generate the workbench prelude (TL;DR, 핵심 contribution, 사전지식 카드) for this {prelude_label}.

CONTENT TYPE: {content_type}. {prelude_guidance}

Steps:
1. {source_reading}
2. Edit workbench.md to fill three sections:

   ## TL;DR
   Replace the placeholder line (_아직 비어있음..._) with 3-5 Korean sentences
   {tldr_description} technical terms in English where the field standard is English.

   ## 핵심 contribution
   Replace `1. \\n2. \\n3. ` with 3 concrete contribution bullets in Korean.
   {takeaway_instruction}
   Also remove the placeholder italics line above the numbered list.

   ## 사전지식 카드
   Replace `_(ingest는 사전지식 카드를 미리 만들지 않음...)_` with 5-10 bullet
   items. Each item: `- **<term>** — <1-2 line Korean explanation>`. {concept_examples}

3. Don't touch ## 섹션별 리뷰, ## Q&A, ## Wrap-up — leave those for the section
   loop.

4. Reply EXACTLY: '✓ prelude done'."""

    system_ctx = (
        f"You are inside {paper_dir}, {prelude_label}-review workspace. "
        "Generate prelude only — TL;DR, contributions, prereqs. "
        "Use Edit tool on workbench.md. Output minimal chat."
    )

    cmd = ["claude", "-p", prompt]
    if cont:
        cmd += ["--continue"]
    cmd += [
        "--append-system-prompt",
        system_ctx,
        "--output-format",
        "stream-json",
        "--include-partial-messages",
        "--verbose",
        "--max-turns",
        "15",
        "--permission-mode",
        "acceptEdits",
    ]
    if model:
        cmd += ["--model", model]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        limit=16 * 1024 * 1024,
        cwd=str(paper_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    start = time.time()
    try:
        assert proc.stdout is not None
        while True:
            if job.cancel_event.is_set():
                proc.terminate()
                return
            if time.time() - start > timeout:
                job.log.append(f"   ⏱ prelude timeout — killing")
                proc.terminate()
                return
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if not line:
                break
            _consume_stream_line(line, job)
        await proc.wait()
        if proc.returncode == 0:
            job.log.append("   ✓ prelude done")
        else:
            err = (
                (await proc.stderr.read()).decode("utf-8", "replace")[-400:]
                if proc.stderr
                else ""
            )
            job.log.append(f"   ⚠ prelude exit {proc.returncode}")
            # The prelude runs first, so an expired login shows up here before
            # a single section is attempted — catch it now rather than after
            # seventeen identical failures.
            _detect_blocker(err + "\n" + "\n".join(job.log[-12:]), job)
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                proc.kill()


# Failures that no amount of retrying fixes, and what to do about each. The
# analyze loop stops on these instead of marching through the remaining
# sections — an expired login fails all seventeen of them identically.
_BLOCKERS = [
    (
        # A newer model picked in the app while the CLI on PATH predates it
        r"does not support this model",
        {
            "kind": "cli_outdated",
            "title": "Claude Code CLI가 선택한 모델보다 오래되었습니다",
            "steps": [
                "터미널에서 `claude update` 실행",
                "`claude --version`으로 새 버전 확인",
                "급하면 모델 선택에서 이전 모델(Opus 5 등)로 바꿔 다시 실행",
            ],
            "command": "claude update",
        },
    ),
    (
        r"authenticat|oauth|not logged in|invalid api key|401",
        {
            "kind": "auth",
            "title": "Claude Code 로그인이 만료되었습니다",
            "steps": [
                "터미널에서 `claude auth login` 실행 후 브라우저에서 로그인",
                "`claude auth status`로 로그인 상태 확인",
                "앱으로 돌아와 Analyze 다시 실행 (서버 재시작 불필요)",
            ],
            "command": "claude auth login",
        },
    ),
    (
        r"rate.?limit|usage limit|429|quota",
        {
            "kind": "rate_limit",
            "title": "사용량 한도에 걸렸습니다",
            "steps": [
                "한도가 풀린 뒤 Analyze를 다시 실행하세요",
                "급하면 모델을 Haiku로 낮춰 재시도할 수 있습니다",
            ],
            "command": "",
        },
    ),
    (
        r"command not found|No such file or directory.*claude|ENOENT",
        {
            "kind": "cli_missing",
            "title": "claude 명령을 찾을 수 없습니다",
            "steps": [
                "Claude Code CLI가 설치돼 있는지 확인: `which claude`",
                "설치돼 있는데도 안 되면 앱을 재시작하세요 (PATH를 다시 읽습니다)",
            ],
            "command": "which claude",
        },
    ),
]


def _detect_blocker(text: str, job: AnalysisJob) -> None:
    """Record why the run cannot continue, and how the user fixes it.

    The text to match on is not only stderr: the CLI reports an expired session
    through its JSON stream, so stderr was empty and the old stderr-only check
    never fired — the user saw "exit 1:" with nothing after it and every
    remaining section failing the same way.
    """
    if job.blocker:
        return
    for pattern, blocker in _BLOCKERS:
        if re.search(pattern, text, re.IGNORECASE):
            job.blocker = blocker
            job.log.append(f"   ℹ {blocker['title']}")
            for i, step in enumerate(blocker["steps"], 1):
                job.log.append(f"      {i}. {step}")
            return


def _consume_stream_line(line: bytes, job: AnalysisJob) -> None:
    try:
        obj = json.loads(line.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return
    t = obj.get("type")
    if t == "system":
        sub = obj.get("subtype")
        if sub == "init":
            job.log.append(f"   ● claude init ({obj.get('model','?')})")
        elif sub == "status":
            job.log.append(f"   · {obj.get('status', '?')}")
        elif sub == "post_turn_summary":
            detail = obj.get("status_detail", "")
            if detail:
                job.log.append(f"   · {detail[:120]}")
    elif t == "stream_event":
        ev = obj.get("event", {})
        et = ev.get("type")
        if et == "content_block_start":
            cb = ev.get("content_block", {})
            if cb.get("type") == "tool_use":
                tool_name = cb.get("name", "")
                tool_input = cb.get("input", {})
                summary = _summarize_tool(tool_name, tool_input)
                job.log.append(f"   ⚙ {summary}")
        elif et == "content_block_delta":
            delta = ev.get("delta", {})
            if delta.get("type") == "text_delta":
                txt = delta.get("text", "")
                job.last_text_preview = (job.last_text_preview + txt)[-200:]
    elif t == "assistant":
        # accumulated text — final form for a content block. We already captured
        # tool_use via stream_event. Just record if there's a tool with full input.
        for c in obj.get("message", {}).get("content", []):
            if c.get("type") == "tool_use":
                tool_name = c.get("name", "")
                tool_input = c.get("input", {})
                # Only log if we haven't via stream_event (delta phase may have
                # already added). Idempotent: dedupe via last log line.
                summary = _summarize_tool(tool_name, tool_input)
                if not job.log or job.log[-1] != f"   ⚙ {summary}":
                    job.log.append(f"   ⚙ {summary}")
    elif t == "result":
        cost = obj.get("total_cost_usd")
        dur = obj.get("duration_ms")
        if cost is not None and dur is not None:
            job.log.append(f"   ⊕ {dur/1000:.1f}s · ${cost:.4f}")
        if obj.get("is_error"):
            job.log.append(f"   ✗ {obj.get('result','')[:200]}")


def _summarize_tool(name: str, input_data: dict) -> str:
    """Compact one-liner of a tool_use event."""
    if name == "Read":
        path = input_data.get("file_path", "?")
        rng = ""
        if input_data.get("offset") or input_data.get("limit"):
            rng = f" [{input_data.get('offset','?')}..+{input_data.get('limit','?')}]"
        return f"Read {Path(path).name}{rng}"
    if name == "Edit":
        path = input_data.get("file_path", "?")
        return f"Edit {Path(path).name}"
    if name == "Write":
        path = input_data.get("file_path", "?")
        return f"Write {Path(path).name}"
    if name == "Bash":
        cmd = input_data.get("command", "")
        return f"Bash: {cmd[:80]}"
    return f"{name}"


def _parse_unfinished_sections(
    paper_dir: Path, workbench_md: str
) -> list[tuple[str, str]]:
    """Returns [(heading, line_range), ...] for sections with the _(미진행)_ marker.

    line_range is read from the <!-- section_id: ... | lines: A-B --> comment,
    falling back to "" if absent.
    """
    start_m = re.search(r"##\s+섹션별 리뷰\s*\n", workbench_md)
    if not start_m:
        return []
    start = start_m.end()
    tail = re.search(r"\n##\s+(?:Q ?& ?A|Wrap-up|메타|정리)\b", workbench_md[start:])
    end = start + tail.start() if tail else len(workbench_md)
    body = workbench_md[start:end]
    chunks = re.split(r"(?=\n### )", body)
    out: list[tuple[str, str]] = []
    for chunk in chunks:
        chunk = chunk.lstrip("\n")
        if not chunk.startswith("### "):
            continue
        head_m = re.match(r"^###\s+(.+?)\s*$", chunk, flags=re.MULTILINE)
        if not head_m:
            continue
        if "(미진행" not in chunk:
            continue
        heading = head_m.group(1)
        # Extract line range from comment
        lr_m = re.search(r"<!--\s*section_id:[^|]*\|\s*lines:\s*(\S+)\s*-->", chunk)
        line_range = lr_m.group(1) if lr_m else ""
        out.append((heading, line_range))
    return out


def _serialize(job: AnalysisJob) -> dict:
    return {
        "job_id": job.job_id,
        "slug": job.slug,
        "status": job.status,
        "phase": job.phase,
        "total": job.total,
        "current": job.current,
        "current_heading": job.current_heading,
        "log_tail": job.log[-300:],
        "last_text_preview": job.last_text_preview,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error": job.error,
        "blocker": job.blocker,
        "failed_sections": list(job.failed_sections),
        "succeeded_sections": list(job.succeeded_sections),
    }
