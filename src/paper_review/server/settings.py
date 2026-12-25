"""Settings endpoints: skills (view/edit) and illustrations (list/add/delete).

The card pool combines the shipped artwork with this Mac's personal images.
Personal files live outside the signed app and the source checkout.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import HTTPException, UploadFile

_SERVER_DIR = Path(__file__).resolve().parent


def _skills_root() -> Path:
    """Where the bundled skills live.

    In a source checkout that's <repo>/skills (server → paper_review → src →
    repo). The frozen .app lays them out as _MEIPASS/skills, and parents[2]
    lands one level ABOVE _MEIPASS there — so Settings → 스킬 came up empty in
    the app while working fine in the browser."""
    import sys

    if getattr(sys, "frozen", False):
        meipass = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        bundled = meipass / "skills"
        if bundled.is_dir():
            return bundled
    return _SERVER_DIR.parents[2] / "skills"


SKILLS_DIR = _skills_root()
CHARS_DIR = _SERVER_DIR / "static" / "characters"
GROUPS_FILE = _SERVER_DIR / "illustration_groups.json"
# Optional, gitignored: personal additions (e.g. characters you drew or that
# you may not redistribute). Merged over the shipped groups, so the repo can
# stay original-artwork-only while a local install keeps its own set.
LOCAL_GROUPS_FILE = _SERVER_DIR / "illustration_groups.local.json"

_IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


# ── Skills ────────────────────────────────────────────────────────────────
def _skill_dir(name: str) -> Path:
    """Resolve a skill name to its directory, guarding against traversal."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name or ""):
        raise HTTPException(400, "bad skill name")
    d = SKILLS_DIR / name
    if not (d.is_dir() and (d / "SKILL.md").is_file()):
        raise HTTPException(404, f"unknown skill {name!r}")
    return d


def _parse_frontmatter(md: str) -> dict:
    if not md.startswith("---"):
        return {}
    end = md.find("\n---", 3)
    if end < 0:
        return {}
    out: dict = {}
    for line in md[3:end].splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            out[k.strip()] = v.strip().strip('"')
    return out


def list_skills() -> list[dict]:
    if not SKILLS_DIR.is_dir():
        return []
    rows = []
    for d in sorted(SKILLS_DIR.iterdir()):
        sk = d / "SKILL.md"
        if not sk.is_file():
            continue
        fm = _parse_frontmatter(sk.read_text(encoding="utf-8"))
        rows.append({"name": d.name, "description": fm.get("description", "")})
    return rows


def read_skill(name: str) -> str:
    return (_skill_dir(name) / "SKILL.md").read_text(encoding="utf-8")


def write_skill(name: str, content: str) -> None:
    if not content.strip():
        raise HTTPException(400, "empty content")
    (_skill_dir(name) / "SKILL.md").write_text(content, encoding="utf-8")


# ── Illustrations ───────────────────────────────────────────────────────────
def _safe_char_name(name: str) -> str:
    """A characters/ filename, no path parts, image extension only."""
    base = Path(name or "").name
    if base != name or base.startswith(".") or any(c in base for c in '"\\?#%\0'):
        raise HTTPException(400, "bad filename")
    if Path(base).suffix.lower() not in _IMG_EXTS:
        raise HTTPException(400, "not an image")
    return base


def _personal_dir() -> Path:
    root = os.environ.get("PAPER_REVIEW_DATA_DIR")
    base = (
        Path(root).expanduser()
        if root
        else Path.home() / "Library" / "Application Support" / "paper-review"
    )
    return base / "illustrations"


def _find_image(name: str, folder: Path, personal: bool) -> Path | None:
    # A checkout can contain a second copy of a private illustration.
    local = folder / name
    if local.is_file() and not local.is_symlink() and not folder.is_symlink():
        return local if personal else None
    if (folder / "_trash" / "bundled" / name).is_file():
        return None
    shipped = CHARS_DIR / name
    if shipped.is_file() and not shipped.is_symlink():
        return shipped
    return None


def list_illustrations(personal: bool = True) -> list[str]:
    folder = _personal_dir()
    names = set()
    for directory in (CHARS_DIR, folder) if personal else (CHARS_DIR,):
        if not directory.is_dir() or directory.is_symlink():
            continue
        for path in directory.iterdir():
            try:
                name = _safe_char_name(path.name)
            except HTTPException:
                continue
            if _find_image(name, folder, personal):
                names.add(name)
    return sorted(names)


def illustration_path(name: str, personal: bool = True) -> Path:
    safe = _safe_char_name(name)
    path = _find_image(safe, _personal_dir(), personal)
    if path is None:
        raise HTTPException(404, "not found")
    return path


def _base_name(filename: str) -> str:
    """corgi-2.jpg / corgi.jpg → 'corgi' (strip extension and a -N variant suffix)."""
    stem = Path(filename).stem
    return re.sub(r"-\d+$", "", stem)


def illustration_groups(personal: bool = True) -> dict:
    """Groups + tag→group map. Group config lists character BASE NAMES; expand
    each to every existing file whose base name matches (base.jpg + base-N.jpg),
    so new variants join automatically. Returns
    {"groups": {name: [files]}, "tag_groups": {tag: group}}."""
    try:
        data = json.loads(GROUPS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"groups": {}, "tag_groups": {}}
    for config in (LOCAL_GROUPS_FILE, _personal_dir() / LOCAL_GROUPS_FILE.name):
        if not personal or not config.is_file():
            continue
        try:
            local = json.loads(config.read_text(encoding="utf-8"))
            for group, names in (local.get("groups") or {}).items():
                data.setdefault("groups", {}).setdefault(group, [])
                for n in names:
                    if n not in data["groups"][group]:
                        data["groups"][group].append(n)
            data.setdefault("tag_groups", {}).update(local.get("tag_groups") or {})
        except Exception:
            pass  # a broken local file must not take the gallery down
    files_by_base: dict[str, list[str]] = {}
    available = list_illustrations() if personal else list_illustrations(False)
    for f in available:
        files_by_base.setdefault(_base_name(f), []).append(f)
    groups: dict[str, list[str]] = {}
    for g, bases in (data.get("groups") or {}).items():
        files = [f for b in bases for f in files_by_base.get(b, [])]
        if files:
            groups[g] = sorted(files)
    tag_groups = {
        str(k).lower(): v
        for k, v in (data.get("tag_groups") or {}).items()
        if v in groups
    }
    return {"groups": groups, "tag_groups": tag_groups}


async def save_illustration(file: UploadFile, name: str = "") -> str:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in _IMG_EXTS:
        raise HTTPException(400, "only image files (jpg/png/gif/webp)")
    # Prefer a user-supplied base name (e.g. "corgi"); else the uploaded filename.
    raw = name.strip() or Path(file.filename or "img").stem
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", raw).strip("-") or "img"
    folder = _personal_dir()
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink():
        raise HTTPException(400, "invalid illustration folder")
    with NamedTemporaryFile(dir=folder, prefix=".upload-") as tmp:
        while chunk := await file.read(1024 * 1024):
            tmp.write(chunk)
        tmp.flush()
        n = 2
        dest = folder / f"{stem}{ext}"
        while True:
            if not (CHARS_DIR / dest.name).exists():
                try:
                    # Publish atomically without replacing a concurrent upload.
                    os.link(tmp.name, dest)
                    return dest.name
                except FileExistsError:
                    pass
            dest = folder / f"{stem}-{n}{ext}"
            n += 1


def trash_illustration(name: str) -> None:
    src = illustration_path(name)
    trash = _personal_dir() / "_trash"
    # Hide a bundled image locally without modifying the signed app. This also
    # handles old checkout images which have a personal copy under the same name.
    original = CHARS_DIR / name
    if original.is_file() and not original.is_symlink():
        hidden = trash / "bundled" / name
        hidden.parent.mkdir(parents=True, exist_ok=True)
        if not hidden.exists():
            shutil.copy2(original, hidden)
    if src.parent == CHARS_DIR:
        return
    trash.mkdir(parents=True, exist_ok=True)
    dest = trash / name
    n = 2
    while dest.exists():
        dest = trash / f"{src.stem}-{n}{src.suffix}"
        n += 1
    shutil.move(str(src), str(dest))
