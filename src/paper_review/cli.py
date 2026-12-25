"""paper-review CLI."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import click

from . import DEFAULT_PORT, SERVICE_ROOT, VELOG_DRAFTS_DIR
from ._paper_reader import runner
from .workbench import read_status, render_initial


@click.group()
@click.version_option()
def main() -> None:
    """Local paper review service — ingest, review with Claude, publish to Velog."""


_ARXIV_RE = re.compile(
    r"(?:arxiv\.org|^\d{4}\.\d{4,5}(?:v\d+)?$|^[a-z\-]+/\d{7}$)", re.I
)


def _source_kind(source: str) -> str:
    """Classify an init SOURCE → 'pdf' | 'arxiv' | 'web'."""
    if source.lower().endswith(".pdf"):
        return "pdf"
    if _ARXIV_RE.search(source):
        return "arxiv"
    if source.lower().startswith(("http://", "https://")):
        return "web"
    return "arxiv"  # bare token → assume arxiv id (legacy behavior)


@main.command()
@click.argument("source")
@click.option(
    "--out-dir",
    type=click.Path(path_type=Path),
    help="Override service root for this item (default: ~/Projects/paper-review-service/<slug>/).",
)
@click.option("--no-figures", is_flag=True, help="Skip figure/image extraction.")
@click.option(
    "--content-type",
    type=click.Choice(["blog", "article", "auto"]),
    default="auto",
    help="Web content type (web sources only; default auto-detect).",
)
@click.option(
    "--no-install-agents",
    is_flag=True,
    help="Skip installing paper-translator / github-investigator subagents.",
)
@click.option(
    "--force", "-f", is_flag=True, help="Overwrite existing folder without prompt."
)
def init(
    source: str,
    out_dir: Path | None,
    no_figures: bool,
    content_type: str,
    no_install_agents: bool,
    force: bool,
) -> None:
    """Ingest content. SOURCE = arxiv ID/URL, local PDF path, or web page URL."""
    kind = _source_kind(source)
    is_pdf = kind == "pdf"
    if is_pdf and not Path(source).exists():
        raise click.ClickException(f"PDF not found: {source}")

    SERVICE_ROOT.mkdir(parents=True, exist_ok=True)
    staging = SERVICE_ROOT / "_staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()

    try:
        if kind == "web":
            click.secho("→ fetch_web.py …", fg="cyan")
            paper = runner.init_web(
                source, staging, content_type=content_type, no_images=no_figures
            )
        else:
            click.secho("→ init_paper.py …", fg="cyan")
            paper = runner.init_paper(source, staging, is_pdf=is_pdf)
    except RuntimeError as e:
        # The fetchers explain themselves (a JS-rendered page, a dead arXiv
        # API). Printing a traceback on top of that buries the one line worth
        # reading — in the app it is all the ingest log ever shows.
        shutil.rmtree(staging, ignore_errors=True)
        click.secho(f"✗ {e}", fg="red", err=True)
        raise SystemExit(1)
    slug = paper["metadata"].get("slug") or runner._find_slug(staging)

    from .library import new_paper_dir

    final_dir = out_dir or new_paper_dir(slug)
    if final_dir.exists():
        if not force and not click.confirm(
            f"{final_dir} already exists. Overwrite?", default=False
        ):
            shutil.rmtree(staging)
            raise click.Abort()
        shutil.rmtree(final_dir)
    final_dir.mkdir(parents=True)

    for f in staging.iterdir():
        shutil.move(str(f), final_dir / f.name)
    shutil.rmtree(staging)

    if is_pdf:
        shutil.copy(source, final_dir / "original.pdf")

    paper_json = final_dir / f"{slug}_paper.json"

    arxiv_id = paper["metadata"].get("arxiv_id")
    # Figures used to be an arXiv-only step, so every paper registered from a
    # PDF arrived with none. The PDF is right here — read it when arXiv has
    # nothing, which also covers arXiv papers without an ar5iv page.
    local_pdf = next(
        (
            p
            for p in (final_dir / "original.pdf", final_dir / f"{slug}.pdf")
            if p.exists()
        ),
        None,
    )
    if not no_figures and (arxiv_id or local_pdf):
        click.secho("→ fetch_figures.py …", fg="cyan")
        figs_path = runner.fetch_figures(arxiv_id or "", final_dir, slug, pdf=local_pdf)
        if figs_path:
            click.secho(f"   figures.json: {figs_path.name}", dim=True)
        else:
            click.secho("   (no figures extracted)", fg="yellow")

    click.secho("→ writing workbench.md skeleton …", fg="cyan")
    (final_dir / "workbench.md").write_text(render_initial(final_dir, slug))

    click.secho("→ build_html.py (viewer) …", fg="cyan")
    try:
        runner.build_viewer(
            paper_json,
            final_dir / "viewer.html",
            skip_validate=True,
        )
    except RuntimeError as e:
        click.secho(f"   viewer build failed (will retry later): {e}", fg="yellow")

    if not no_install_agents:
        installed = runner.install_subagents()
        if installed:
            click.secho(f"→ installed subagents: {', '.join(installed)}", fg="cyan")

    click.secho(f"\n✓ ready at: {final_dir}", fg="green")
    click.echo(f"  workbench: {final_dir / 'workbench.md'}")
    click.echo(f"  viewer:    {final_dir / 'viewer.html'}")
    click.echo()
    click.echo("Next:")
    click.echo(f"  paper-review session {slug}     # cd + claude")
    click.echo(f"  paper-review serve              # localhost:{DEFAULT_PORT}")


@main.command(name="list")
def list_cmd() -> None:
    """List all papers under the service root with their status."""
    from .library import iter_papers

    if not SERVICE_ROOT.exists():
        click.echo("(no papers yet)")
        return
    rows = []
    for d in sorted(iter_papers()):
        if not d.is_dir() or d.name.startswith("_") or d.name.startswith("."):
            continue
        wb = d / "workbench.md"
        if not wb.exists():
            continue
        rows.append((d.name, read_status(wb)))
    if not rows:
        click.echo("(no papers yet)")
        return
    width = max(len(s) for s, _ in rows)
    for slug, status in rows:
        click.echo(f"  {slug.ljust(width)}  {status}")


@main.command()
@click.argument("slug")
@click.option("-y", "--yes", is_flag=True, help="Skip confirmation.")
def rm(slug: str, yes: bool) -> None:
    """Delete a paper's working directory."""
    from .library import paper_dir as _find

    target = _find(slug) or (SERVICE_ROOT / slug)
    if not target.exists():
        raise click.ClickException(f"Not found: {target}")
    if not yes and not click.confirm(f"Delete {target}?", default=False):
        raise click.Abort()
    shutil.rmtree(target)
    click.secho(f"✓ removed {target}", fg="green")


@main.command()
@click.option("--host", default="127.0.0.1")
@click.option("--port", default=DEFAULT_PORT, type=int)
def serve(host: str, port: int) -> None:
    """Start the local FastAPI server (read-only gallery + paper detail).

    Also binds port 80 (unprivileged on macOS) and registers the mDNS name
    paper-review.local, so the pretty URL http://paper-review.local/ works on
    this Mac and on phones in the same Wi-Fi — best effort, silently skipped
    when the port or dns-sd is unavailable.
    """
    try:
        import uvicorn
    except ImportError:
        raise click.ClickException("uvicorn not installed. Run: uv pip install -e .")
    import asyncio

    from .pretty_host import start_mdns_proxy
    from .server.app import app as fastapi_app

    click.secho(f"→ paper-review serve on http://{host}:{port}", fg="cyan")

    async def _run() -> None:
        servers = [uvicorn.Server(uvicorn.Config(fastapi_app, host=host, port=port))]
        if port != 80:
            # Pretty-URL listener. macOS only allows unprivileged low-port
            # binds on the WILDCARD address (127.0.0.1:80 → EACCES), so the
            # socket is 0.0.0.0 — but an app middleware rejects any non-
            # loopback client on port 80, keeping it effectively local-only.
            try:
                import socket

                probe = socket.socket()
                probe.bind(("0.0.0.0", 80))
                probe.close()
                servers.append(
                    uvicorn.Server(uvicorn.Config(fastapi_app, host="0.0.0.0", port=80))
                )
                click.secho(
                    "→ pretty URL: http://paper-review.local/ (this Mac only)",
                    fg="cyan",
                )
            except OSError as e:
                click.secho(
                    f"· port 80 unavailable ({e}) — pretty URL off", fg="yellow"
                )
        mdns = start_mdns_proxy() if len(servers) > 1 else None
        try:
            await asyncio.gather(*(s.serve() for s in servers))
        finally:
            if mdns is not None:
                mdns.terminate()

    asyncio.run(_run())


@main.command()
def app() -> None:
    """Launch the desktop app (native window over the local server)."""
    from .app import run_app

    run_app()


@main.command()
@click.argument("slug")
def session(slug: str) -> None:
    """cd into the paper's folder and launch claude."""
    from .library import paper_dir as _find

    target = _find(slug) or (SERVICE_ROOT / slug)
    if not target.exists():
        raise click.ClickException(f"Not found: {target}")
    click.secho(f"→ starting claude in {target}", fg="cyan")
    try:
        subprocess.run(["claude"], cwd=str(target), check=False)
    except FileNotFoundError:
        raise click.ClickException("`claude` CLI not found on PATH.")


@main.group()
def remote() -> None:
    """Manual sync with the Vercel remote slot (mobile continuation)."""


@remote.command(name="push")
@click.argument("slug")
def remote_push(slug: str) -> None:
    """Replace the remote slot with SLUG's workbench (+ figures)."""
    from .remote import push as _push

    out = _push(slug, SERVICE_ROOT)
    click.secho(f"✓ pushed {out['slug']} (rev {out['rev']}) → {out['url']}", fg="green")


@remote.command(name="pull")
def remote_pull() -> None:
    """Write the remote slot's workbench back to the local paper (.bak first)."""
    from .remote import pull as _pull

    out = _pull(SERVICE_ROOT)
    if out["changed"]:
        click.secho(
            f"✓ pulled {out['slug']} (rev {out['rev']}) — workbench updated, .bak saved",
            fg="green",
        )
    else:
        click.secho(
            f"· {out['slug']} already up to date (rev {out['rev']})", fg="yellow"
        )


@main.command()
@click.option(
    "--schedule",
    type=click.Choice(["on", "off"]),
    help="Turn the Monday morning run on or off instead of running now.",
)
def recommend(schedule: str | None) -> None:
    """Recommend trending papers that fit the current work."""
    from . import recommend as rec
    from .app import _augment_path

    _augment_path()  # launchd starts with a minimal PATH, like Finder does
    try:
        if schedule:
            rec.set_schedule(schedule == "on")
            click.echo(f"schedule: {schedule}")
            return
        picks = rec.run()
    except rec.RecommendError as e:
        raise click.ClickException(str(e))
    if picks is None:
        click.echo("already running")
        return
    for p in picks:
        click.echo(f"{p['arxiv_id']}  {p['title']}")
    click.echo(f"{len(picks)} recommended")
    rec.notify(picks)


@main.command(name="export-draft")
@click.argument("slug")
@click.option(
    "--drafts-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Where to write the Velog draft (default: configured drafts dir).",
)
def export_draft(slug: str, drafts_dir: Path | None) -> None:
    """Transform workbench.md → Velog draft markdown in drafts/."""
    from .config import get_drafts_dir
    from .publish.transform import workbench_to_draft

    drafts_dir = drafts_dir or get_drafts_dir()
    from .library import paper_dir as _find

    _d = _find(slug) or (SERVICE_ROOT / slug)
    src = _d / "workbench.md"
    if not src.exists():
        raise click.ClickException(f"workbench.md not found: {src}")
    drafts_dir.mkdir(parents=True, exist_ok=True)
    dest = drafts_dir / f"{slug}.md"
    workbench_to_draft(src, dest, paper_dir=_d)
    click.secho(f"✓ wrote {dest}", fg="green")


@main.command(
    name="_run-script",
    hidden=True,
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
)
@click.argument("script")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def _run_script(script: str, args: tuple[str, ...]) -> None:
    """Internal: run a vendored _paper_reader script in-process so the pipeline
    works in a frozen .app (where `python <file>` isn't available). Invoked by
    runner._run via self-re-exec."""
    import importlib.util

    from ._paper_reader import SCRIPTS_DIR

    # Put the scripts dir on sys.path so sibling imports (e.g. fetch_web's
    # `from fetch_figures import ...`) resolve, then load the target by file
    # path — robust whether running from source or a frozen bundle.
    sys.path.insert(0, str(SCRIPTS_DIR))
    name = Path(script).stem
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / script)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    saved = sys.argv
    sys.argv = [script, *args]
    try:
        mod.main()
    finally:
        sys.argv = saved


if __name__ == "__main__":
    main()


@main.command("tidy-sections")
@click.argument("slugs", nargs=-1)
@click.option("--apply", "do_apply", is_flag=True, help="Actually remove them.")
def tidy_sections(slugs: tuple[str, ...], do_apply: bool) -> None:
    """Drop review sections that the current index rules would never create.

    Chapter titles with no body, table rows and prompt-template list items used
    to become sections. Ingest no longer creates them; this cleans up papers
    taken in before that. Prints what it would do unless --apply is given.
    """
    from .library import iter_papers, paper_dir as find_dir
    from . import tidy

    dirs = [find_dir(s) for s in slugs] if slugs else sorted(iter_papers())
    total = written = 0
    for d in dirs:
        if d is None:
            continue
        rows = tidy.plan(d)
        if not rows:
            continue
        total += len(rows)
        written += sum(1 for _, _, w in rows if w > 200)
        click.echo(f"\n{d.name} — {len(rows)}개")
        for heading, why, w in rows:
            mark = "  ← 해설 작성됨" if w > 200 else ""
            click.echo(f"    [{why}] {heading[:70]}{mark}")
        if do_apply:
            tidy.apply(d)
    if not total:
        click.echo("정리할 섹션이 없습니다.")
    elif do_apply:
        click.echo(f"\n{total}개 제거 완료 (각 논문 .history/ 에 이전 버전 보관).")
    else:
        click.echo(
            f"\n미리보기 — 총 {total}개"
            + (f" (해설이 작성된 것 {written}개 포함)" if written else "")
            + ". 실제로 지우려면 --apply 를 붙이세요."
        )
