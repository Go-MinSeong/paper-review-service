from fastapi.testclient import TestClient

from paper_review.server.app import app

client = TestClient(app)


def test_read_only_routes_ok():
    for path in ["/", "/tags", "/skills", "/illustrations", "/illustration-groups"]:
        assert client.get(path).status_code == 200, path


def test_new_content_dialog_has_keyboard_and_screen_reader_contract():
    html = client.get("/").text
    assert 'role="dialog" aria-modal="true"' in html
    assert 'aria-labelledby="modal-new-title"' in html
    assert 'role="tablist"' in html and 'role="tabpanel"' in html
    assert 'aria-labelledby="tab-arxiv-control"' in html
    assert 'role="note"' in html and "Vercel Blob의 공개 객체" in html
    css = client.get("/static/gallery.css").text
    assert "max-height: calc(100dvh - 16px)" in css
    assert "overflow-y: auto" in css
    js = client.get("/static/gallery.js").text
    assert "modalReturnFocus.focus()" in js
    assert "e.key === 'Tab'" in js
    assert "ArrowLeft" in js and "ArrowRight" in js
    assert "Vercel Blob에 공개 문서로 저장됩니다" in js
    assert "기존 슬롯 내용은 사라집니다" in js
    dialog = client.get("/static/ui-dialog.js").text
    assert "danger && cancelBtn" in dialog
    assert "document.activeElement === cancelBtn" in dialog


def test_detail_toolbar_remains_reachable_in_compact_windows():
    css = client.get("/static/detail.css").text
    assert ".topbar { overflow-x: auto" in css
    assert ".topbar::after" in css
    assert "html.in-app .layout { height: calc(100vh - 79px)" in css
    assert "height: calc(100vh - 51px)" in css


def test_unknown_paper_404():
    assert client.get("/paper/definitely-not-a-real-slug").status_code == 404


def test_skill_roundtrip_no_mutation():
    skills = client.get("/skills").json()
    if not skills:
        return
    name = skills[0]["name"]
    md = client.get(f"/skills/{name}").text
    assert md.strip()
    # write the same content back — must succeed and not change the file
    assert client.put(f"/skills/{name}", content=md).status_code == 200
    assert client.get(f"/skills/{name}").text == md


def test_bad_skill_name_404():
    assert client.get("/skills/no_such_skill_xyz").status_code == 404


def test_status_patch_helpers():
    from paper_review.server.tags import STATUSES, _set_status_in_text

    assert "archived" in STATUSES
    t = "---\nslug: x\nstatus: in_progress\n---\n# b\n"
    out = _set_status_in_text(t, "archived")
    assert "status: archived\n" in out and "slug: x" in out
    # inserts when the line is missing
    assert "status: exported" in _set_status_in_text("---\nslug: y\n---\n", "exported")


def test_status_patch_unknown_slug_404():
    r = client.patch(
        "/paper/definitely-not-a-real-slug/status", json={"status": "archived"}
    )
    assert r.status_code == 404


def test_auth_failure_is_detected_from_the_stream_not_just_stderr():
    """The CLI reports an expired session through its JSON stream, so stderr was
    empty and the old stderr-only check said nothing — the user saw
    "exit 1:" and every remaining section failing the same way."""
    from paper_review.server.analyze import AnalysisJob, _detect_blocker

    j = AnalysisJob(slug="x", job_id="t")
    j.log.append("   ✗ Failed to authenticate: OAuth session expired")
    _detect_blocker("" + "\n" + "\n".join(j.log), j)  # stderr really is empty
    assert j.blocker and j.blocker["kind"] == "auth"
    assert j.blocker["command"] == "claude auth login"
    assert any("claude auth login" in l for l in j.log)

    j2 = AnalysisJob(slug="y", job_id="t2")
    _detect_blocker("connection reset by peer", j2)
    assert j2.blocker is None and not j2.log


def test_a_cli_older_than_the_picked_model_says_to_update():
    """Picking Opus 5.5 with Claude Code 2.1.243 on PATH fails every section
    with a 400 that names neither the CLI nor the fix in the app."""
    from paper_review.server.analyze import AnalysisJob, _detect_blocker

    j = AnalysisJob(slug="x", job_id="t")
    j.log.append(
        "   ✗ API Error: 400 Claude Code 2.1.243 does not support this model; "
        "version 2.1.280 or newer is required."
    )
    _detect_blocker("\n".join(j.log), j)
    assert j.blocker and j.blocker["kind"] == "cli_outdated"
    assert j.blocker["command"] == "claude update"


def test_settings_never_returns_the_remote_token():
    s = client.get("/settings").json()
    assert "remote_token" not in s
    assert isinstance(s["remote_token_set"], bool)


def test_settings_panes_save_independently(tmp_path, monkeypatch):
    """Each pane PUTs only its own fields — saving the mobile slot must not
    wipe the publish path, and vice versa."""
    from paper_review import config as C, remote as R

    monkeypatch.setattr(C, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(R, "CONFIG_PATH", tmp_path / "remote.json")
    monkeypatch.delenv("PAPER_REVIEW_REMOTE_URL", raising=False)
    monkeypatch.delenv("PAPER_REVIEW_REMOTE_TOKEN", raising=False)
    monkeypatch.delenv("PAPER_REVIEW_DRAFTS_DIR", raising=False)

    assert (
        client.put("/settings", json={"drafts_dir": "/tmp/vault/drafts"}).status_code
        == 200
    )
    assert (
        client.put(
            "/settings",
            json={"remote_url": "https://a.vercel.app", "remote_token": "t"},
        ).status_code
        == 200
    )

    s = client.get("/settings").json()
    assert s["drafts_dir"] == "/tmp/vault/drafts"  # survived the mobile save
    assert s["remote_url"] == "https://a.vercel.app"
    assert s["remote_token_set"] is True

    # a relative publish path is still rejected
    assert (
        client.put("/settings", json={"drafts_dir": "relative/dir"}).status_code == 400
    )
    # and a URL without a token (none stored yet) is too
    R.save_config("", None)
    assert (
        client.put("/settings", json={"remote_url": "https://a.vercel.app"}).status_code
        == 400
    )


def test_pages_make_room_for_the_traffic_lights_in_the_app():
    """The desktop window runs its content under a transparent titlebar, so both
    pages must detect the app and offset their top strip — otherwise the traffic
    lights land on the sidebar brand / topbar controls."""
    from paper_review.server.app import _STATIC_DIR

    for path in ("/", "/paper/2505.16854"):
        r = client.get(path)
        if r.status_code == 404:
            continue  # that paper isn't in this checkout
        assert 'classList.add("in-app")' in r.text, path

    css = (_STATIC_DIR / "gallery.css").read_text()
    assert "html.in-app .sidebar" in css and "--titlebar-h" in css
    detail = (_STATIC_DIR / "detail.css").read_text()
    assert "html.in-app .topbar" in detail


def test_papers_json_lets_an_open_window_refresh():
    """The gallery embeds its list at render time; the desktop app has no
    address bar, so a window left open must be able to re-read it."""
    r = client.get("/papers.json")
    assert r.status_code == 200
    rows = r.json()
    assert isinstance(rows, list)
    if rows:
        assert {"slug", "status", "tags"} <= set(rows[0])


def test_gallery_refreshes_on_focus():
    from paper_review.server.app import _STATIC_DIR

    js = (_STATIC_DIR / "gallery.js").read_text()
    assert "'/papers.json'" in js
    assert "addEventListener('focus'" in js and "visibilitychange" in js
    # the list has to be reassignable for the refresh to land
    assert "let papers = JSON.parse" in js


def test_delete_moves_to_trash_and_save_keeps_history(tmp_path, monkeypatch):
    """The review is the product: deleting a card and saving over it were both
    one-way doors."""
    import paper_review.server.app as A

    import paper_review

    monkeypatch.setattr(paper_review, "SERVICE_ROOT", tmp_path)
    monkeypatch.setattr(A, "SERVICE_ROOT", tmp_path)
    d = tmp_path / "2600.99999"
    d.mkdir()
    (d / "workbench.md").write_text("---\nstatus: in_progress\n---\n# v1\n")

    # saving keeps the previous text
    r = client.put("/paper/2600.99999/workbench.md", json={"text": "# v2\n"})
    assert r.status_code == 200
    snaps = list((d / ".history").glob("workbench-*.md"))
    assert len(snaps) == 1 and "# v1" in snaps[0].read_text()
    assert (d / "workbench.md").read_text() == "# v2\n"

    # …and only the last few, so it can't grow without bound
    for i in range(3, 12):
        import os, time

        os.utime(d / "workbench.md", (time.time() + i, time.time() + i))
        client.put("/paper/2600.99999/workbench.md", json={"text": f"# v{i}\n"})
    assert len(list((d / ".history").glob("workbench-*.md"))) <= A._HISTORY_KEEP

    # deleting moves the folder aside instead of destroying it
    assert client.delete("/paper/2600.99999").status_code == 200
    assert not d.exists()
    moved = list((tmp_path / "_trash").glob("2600.99999-*"))
    assert len(moved) == 1 and (moved[0] / "workbench.md").exists()


def test_paper_rows_are_cached_until_the_file_changes(tmp_path, monkeypatch):
    """Building a row parses workbench.md and a figures JSON that can be several
    MB — at 100+ papers that ran on every gallery load."""
    import json as _json
    import paper_review.server.app as A

    import paper_review

    monkeypatch.setattr(paper_review, "SERVICE_ROOT", tmp_path)
    monkeypatch.setattr(A, "SERVICE_ROOT", tmp_path)
    A._ROW_CACHE.clear()
    d = tmp_path / "2600.88888"
    d.mkdir()
    (d / "workbench.md").write_text('---\nstatus: to_read\ntitle_en: "One"\n---\n')
    (d / "2600.88888_figures.json").write_text(_json.dumps([{"id": "f1"}]))

    assert A._list_papers()[0]["title_en"] == "One"
    parses = []
    real = A._read_frontmatter
    monkeypatch.setattr(
        A, "_read_frontmatter", lambda p: (parses.append(p), real(p))[1]
    )

    A._list_papers()
    assert parses == [], "unchanged papers must not be re-read"

    import os, time

    (d / "workbench.md").write_text('---\nstatus: to_read\ntitle_en: "Two"\n---\n')
    os.utime(d / "workbench.md", (time.time() + 5, time.time() + 5))
    assert A._list_papers()[0]["title_en"] == "Two", "an edit must invalidate it"
    assert parses, "…by actually re-reading the file"


def test_report_can_be_downloaded_as_a_file():
    """The desktop app can't print the report — pywebview's window.print()
    prints the top-level web view and the report lives in an iframe, so the
    export button did nothing there. A file download always works."""
    import paper_review.server.app as A

    slugs = [p["slug"] for p in A._list_papers()]
    target = next(
        (s for s in slugs if (A.SERVICE_ROOT / s / "report.html").exists()), None
    )
    if not target:
        return  # no report in this checkout
    plain = client.get(f"/paper/{target}/report")
    assert "content-disposition" not in plain.headers  # inline for the iframe
    dl = client.get(f"/paper/{target}/report", params={"download": 1})
    assert dl.status_code == 200
    assert (
        dl.headers["content-disposition"]
        == f'attachment; filename="{target}-report.html"'
    )
    assert dl.content == plain.content


def test_summary_without_a_report_shows_the_report_outline():
    """Summary used to fall back to the workbench with the excerpt/translation
    hidden — the pre-2.4 idea of a summary. A newly registered paper therefore
    showed 파이프라인 / Wrap-up / 메타 / 요약, structure that was retired, and only
    Generate Report made it current."""
    from paper_review.server.app import _STATIC_DIR

    js = (_STATIC_DIR / "detail.js").read_text()
    assert "renderSummaryPlaceholder" in js
    assert "REPORT_OUTLINE" in js
    for sec in ("TL;DR", "개념", "배경", "방법론", "실험", "한계", "후속 연구"):
        assert sec in js, sec
    # the fallback must not render the workbench any more
    i = js.index("No report yet.")
    block = js[i : i + 900]  # the explanatory comment is long
    assert 'style.display = "none"' in block
    # papers analyzed before the block consolidation still count as analyzed
    assert "wb-label-summary" in js and "wb-label-translation" in js


def test_table_figures_never_render_as_broken_images(tmp_path):
    """Tables are extracted as HTML, so /fig/<tbl> has no bytes: a report that
    referenced one with <img> showed a broken image where the table belonged."""
    import json as _json
    import paper_review.server.app as A

    d = tmp_path / "2600.77777"
    d.mkdir()
    (d / "2600.77777_figures.json").write_text(
        _json.dumps([{"id": "tbl1", "html": "<table><tr><td>8192</td></tr></table>"}])
    )
    out = A._inline_table_figs(
        '<p>x</p><img class="paper-fig" src="/paper/2600.77777/fig/tbl1">', d
    )
    assert "<img" not in out and "8192" in out
    # image figures must be left alone
    assert "<img" in A._inline_table_figs('<img src="/paper/x/fig/tbl9">', d)


def test_the_printable_report_is_a_top_level_page_with_a_way_back(
    tmp_path, monkeypatch
):
    """WKWebView prints only the top-level web view, so the app navigates to the
    report to export it — which strands the user unless the page links back."""
    import paper_review.server.app as A
    from fastapi.testclient import TestClient

    d = tmp_path / "2600.66666"
    d.mkdir()
    (d / "workbench.md").write_text("---\nstatus: to_read\n---\n")
    (d / "report.html").write_text("<html><body><h1>R</h1></body></html>")
    monkeypatch.setattr(A, "_paper_dir", lambda slug: d)
    c = TestClient(A.app)

    plain = c.get("/paper/2600.66666/report").text
    assert "pr-printbar" not in plain, "the embedded iframe must stay clean"

    printable = c.get("/paper/2600.66666/report?print=1").text
    assert "window.print()" in printable
    assert 'href="/paper/2600.66666"' in printable, "no way back to the review"


def test_registration_tags_the_paper_before_reporting_done(monkeypatch):
    """The gallery navigates to the paper the moment a job reports done and
    stops polling, so tagging afterwards was a race the paper could lose — with
    nothing in the log to say it had."""
    import asyncio

    from paper_review.server import ingest

    class _FakeStdout:
        async def readline(self):
            return b""

    class _FakeProc:
        returncode = 0
        stdout = _FakeStdout()

        async def wait(self):
            return 0

    async def fake_exec(*a, **kw):
        return _FakeProc()

    seen = {}

    async def fake_auto_tag(job):
        seen["status_when_tagging"] = job.status
        job.log.append("✓ auto-tags: a, b")

    monkeypatch.setattr(ingest.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(ingest, "_auto_tag", fake_auto_tag)
    monkeypatch.setattr(ingest, "_detect_slug_post_hoc", lambda job: None)

    job = ingest.IngestJob(job_id="t", source="2600.00001", is_pdf=False)
    asyncio.run(ingest._run_ingest(job))

    assert job.status == "done"
    assert seen["status_when_tagging"] != "done", "tagged after the UI left"
    assert any("auto-tags" in l for l in job.log)


def test_report_follows_the_app_theme_not_the_os(tmp_path, monkeypatch):
    """Each report froze whatever palette the model wrote that day, and adapted
    — if at all — to macOS rather than the app's own theme."""
    import paper_review.server.app as A
    from fastapi.testclient import TestClient

    d = tmp_path / "2600.55555"
    d.mkdir()
    (d / "workbench.md").write_text("---\nstatus: to_read\n---\n")
    (d / "report.html").write_text(
        "<html><head><style>:root{--bg:#0d1117}"
        "@media (prefers-color-scheme: light){:root{--bg:#fff}"
        "nav{background:#eee}}</style></head><body>R</body></html>"
    )
    monkeypatch.setattr(A, "_paper_dir", lambda slug: d)
    c = TestClient(A.app)

    for theme in ("light", "dark"):
        html = c.get(f"/paper/2600.55555/report?theme={theme}").text
        assert f"prTheme='{theme}'" in html
        assert f"html[data-pr-theme='{theme}']" in html

    html = c.get("/paper/2600.55555/report?theme=dark").text
    # the report's own block must survive, re-aimed at the attribute — it holds
    # more than variables (that nav background) and those followed the OS too
    assert "@media (prefers-color-scheme: light)" not in html
    assert "nav{background:#eee}" in html


def test_every_report_carries_the_contrast_guard_and_prints_on_white(
    tmp_path, monkeypatch
):
    """Reports name their colour variables freely, so a palette override missed
    the intonation report's --fg-dim: pale text on white, worse in the PDF where
    the dark card backgrounds were dropped. The guard checks rendered contrast
    instead, and a printout is always light with its backgrounds kept."""
    import paper_review.server.app as A
    from fastapi.testclient import TestClient

    d = tmp_path / "2600.44444"
    d.mkdir()
    (d / "workbench.md").write_text("---\nstatus: to_read\n---\n")
    (d / "report.html").write_text(
        "<html><head><style>:root{--bg:#0e1116;--fg-dim:#a3adbb}"
        "@media (prefers-color-scheme: light){:root{--bg:#f7f8fa}}</style></head>"
        "<body><p style='color:var(--fg-dim)'>흐린 글자</p></body></html>"
    )
    monkeypatch.setattr(A, "_paper_dir", lambda slug: d)
    c = TestClient(A.app)

    for q in ("?theme=light", "?theme=dark", ""):
        html = c.get(f"/paper/2600.44444/report{q}").text
        assert "id='pr-contrast'" in html, q
        assert "print-color-adjust:exact" in html, q

    printed = c.get("/paper/2600.44444/report?print=1&theme=dark").text
    assert "prTheme='light'" in printed and "prTheme='dark'" not in printed
