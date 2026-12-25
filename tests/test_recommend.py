"""Recommendations: what gets in, what survives a failure, where it is stored."""

from datetime import date

import httpx
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

import paper_review
from paper_review import recommend as rec
from paper_review.server.app import app

TODAY = date(2026, 12, 28)
client = TestClient(app)


def paper(aid, **kw):
    return {"arxiv_id": aid, "title": f"T {aid}", "tldr": "t", "abstract": "a", **kw}


def pick(aid):
    return {"arxiv_id": aid, "reason": "r", "applies_to": "w", "limitation": "l"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "daily").mkdir(parents=True)
    (vault / "daily" / "2026-12-24.md").write_text(
        "# d\n\n## Brief\nskip me\n\n## Done\n- LoRA eval\n\n## Notes\nprivate\n"
    )
    (vault / "todo.md").write_text("- [ ] open one\n- [x] closed one\n")
    monkeypatch.setenv("VAULT_PATH", str(vault))
    monkeypatch.setenv("PAPER_REVIEW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(rec.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(rec.time, "sleep", lambda s: None)


def serve(monkeypatch, papers):
    cands = [rec._candidate(p, p["arxiv_id"], n) for n, p in enumerate(papers, 1)]
    monkeypatch.setattr(rec, "fetch_candidates", lambda today: cands)


def answer(monkeypatch, ids, picks):
    asked = []

    def fake(prompt, schema):
        asked.append(prompt)
        return {"ids": ids} if "ids" in schema["properties"] else {"picks": picks}

    monkeypatch.setattr(rec, "_ask", fake)
    return asked


def test_fetch_reads_every_page_and_keeps_only_arxiv_papers():
    pages = {
        "1": {
            "results": [paper("2612.00001"), {"arxiv_id": None}],
            "next_page": 2,
        },
        "2": {
            "results": [
                paper("2612.00001"),
                paper(
                    "2612.00002",
                    repositories=[
                        {"url": "javascript:alert(1)", "num_stars": 9},
                        {"url": "https://x/a", "num_stars": 50},
                        {"url": "https://x/b", "num_stars": 3, "is_official": True},
                    ],
                ),
            ],
            "next_page": None,
        },
    }
    sent = []

    def handler(req):
        sent.append(str(req.url))
        return httpx.Response(200, json=pages[req.url.params["page"]])

    out = rec.fetch_candidates(
        TODAY, httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert [(c["arxiv_id"], c["rank"]) for c in out] == [
        ("2612.00001", 1),
        ("2612.00002", 4),
    ]
    assert out[1]["code_url"] == "https://x/b" and out[1]["code_official"]
    assert "start_date=2026-12-15" in sent[0] and "LoRA" not in "".join(sent)


def test_run_skips_known_papers_and_rejects_ids_not_offered(
    monkeypatch, _isolated_service_root
):
    have = _isolated_service_root / "papers" / "to_read" / "2612.00001"
    have.mkdir(parents=True)
    (have / "workbench.md").write_text("---\ntags: [vlm]\n---\n")
    serve(monkeypatch, [paper(f"2612.0000{n}") for n in range(1, 5)])
    asked = answer(
        monkeypatch,
        ["2612.00001", "2612.00002", "2612.00003", "9999.99999"],
        [pick("2612.00002"), pick("2612.00002"), pick("2612.00004"), pick("evil")],
    )
    # 00004 was on the list but not on the shortlist, so the final pass never saw it
    assert [p["arxiv_id"] for p in rec.run(TODAY)] == ["2612.00002"]
    assert "[2612.00001]" not in asked[0] and "vlm(1)" in asked[0]
    assert "LoRA eval" in asked[0] and "open one" in asked[0]
    for private in ("skip me", "private", "closed one"):
        assert private not in asked[0]
    # a second run does not offer it again
    asked.clear()
    rec.run(TODAY)
    assert "[2612.00002]" not in asked[0] and "[2612.00003]" in asked[0]


def test_failure_keeps_earlier_picks_and_shows_the_cause(monkeypatch):
    serve(monkeypatch, [paper("2612.00002"), paper("2612.00003")])
    answer(monkeypatch, ["2612.00002"], [pick("2612.00002")])
    rec.run(TODAY)

    def boom(*a):
        raise rec.RecommendError("no network")

    for step in ("fetch_candidates", "_ask"):
        with monkeypatch.context() as m:
            m.setattr(rec, step, boom)
            with pytest.raises(rec.RecommendError):
                rec.run(TODAY)
        got = client.get("/recommend.json").json()
        assert [i["arxiv_id"] for i in got["items"]] == ["2612.00002"]
        assert got["last_run"]["error"] == "no network"
        assert got["running"] is False


def test_two_runs_do_not_overlap():
    with rec._lock("run"):
        assert rec.run(TODAY) is None
        assert client.post("/recommend/run").status_code == 409


def test_results_stay_outside_the_library(monkeypatch):
    monkeypatch.delenv("PAPER_REVIEW_DATA_DIR")
    d = rec.data_dir().resolve()
    assert paper_review.SERVICE_ROOT.resolve() not in d.parents
    assert d.parts[-4:-1] == ("Library", "Application Support", "paper-review")


def test_dismiss_and_library_state(monkeypatch, _isolated_service_root):
    serve(monkeypatch, [paper("2612.00002")])
    answer(monkeypatch, ["2612.00002"], [pick("2612.00002")])
    rec.run(TODAY)
    url = "/recommend/2612.00002"
    assert client.patch(url, json={"dismissed": True}).status_code == 200
    item = client.get("/recommend.json").json()["items"][0]
    assert item["dismissed"] and not item["in_library"]
    assert "T 2612.00002" in rec.library_notes([item]).splitlines()[-1]
    assert client.patch("/recommend/x", json={"dismissed": True}).status_code == 404
    (_isolated_service_root / "papers" / "to_read" / "2612.00002").mkdir(parents=True)
    assert client.get("/recommend.json").json()["items"][0]["in_library"]


def test_other_hosts_cannot_read_reasons():
    r = client.get("/recommend.json", headers={"host": "evil.example"})
    assert r.status_code == 403
    lan = TestClient(app, client=("192.168.0.9", 1))
    assert lan.get("/recommend.json").status_code == 403


def test_cli_notifies_only_when_there_are_picks(monkeypatch):
    from paper_review.cli import main

    calls = []
    monkeypatch.setattr(rec.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(rec, "run", lambda: [])
    assert CliRunner().invoke(main, ["recommend"]).exit_code == 0
    assert calls == []
    hit = {"title": "New paper", "arxiv_id": "2612.1", "reason": "secret work"}
    monkeypatch.setattr(rec, "run", lambda: [hit])
    CliRunner().invoke(main, ["recommend"])
    assert "New paper" in calls[0] and "secret work" not in " ".join(calls[0])


def test_schedule_is_monday_morning(monkeypatch):
    import plistlib

    cmds = []

    def fake(cmd, **kw):
        cmds.append(cmd[1])
        return rec.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(rec.subprocess, "run", fake)
    client.put("/recommend/schedule", json={"on": True})
    plist = plistlib.loads(rec.plist_path().read_bytes())
    assert plist["StartCalendarInterval"] == {"Weekday": 1, "Hour": 8, "Minute": 30}
    assert plist["ProgramArguments"][-1] == "recommend"
    assert client.get("/recommend.json").json()["scheduled"] is True
    client.put("/recommend/schedule", json={"on": False})
    assert not rec.plist_path().exists()
    assert cmds == ["bootout", "bootstrap", "bootout"]
