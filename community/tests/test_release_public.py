"""What holds in the private repository and in the public copy: documents, notices, workflows, hashes."""
import hashlib
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
RELEASE = ROOT / "community" / "release"


def test_every_skill_the_app_ships_is_known_by_its_hash():
    """In the exported tree this proves that a rewritten skill is still replaced in a business's folder."""
    from bizbuilder import skill_gates
    known = json.loads((ROOT / "bizbuilder/data/skill_hashes.json").read_text(encoding="utf-8"))
    for p in sorted((ROOT / "bizbuilder/agent_skills").glob("*.md")):
        for data in {p.read_bytes(), *skill_gates.variants(p.read_bytes())}:
            assert hashlib.sha256(data).hexdigest() in known[p.name], p.name


def test_the_notice_names_everything_an_installer_holds():
    public = RELEASE.parent / "public" / "NOTICE"
    notice = (public if public.exists() else ROOT / "NOTICE").read_text(encoding="utf-8").lower()
    runtime = ROOT / "community" / "runtime"
    names = {row.split(" @ ")[0].lower() for lock in (runtime / "locks").glob("*.txt")
             for row in lock.read_text(encoding="utf-8").splitlines() if " @ " in row}
    lock = json.loads((runtime / "runtime.lock.json").read_text(encoding="utf-8"))
    names |= {lock[k]["name"].split(" (")[0].lower() for k in ("python", "codex", "dsh", "git")}
    assert len(names) > 30 and sorted(n for n in names if not re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", notice)) == []


def test_the_links_in_the_public_documents_lead_somewhere():
    public = RELEASE.parent / "public"                       # its files stand at the root of the public repository
    top = public if public.exists() else ROOT
    docs = [p for p in (*top.glob("*.md"), ROOT / "community" / "README.md") if p.is_file()]
    assert len(docs) >= 4
    for doc in docs:
        at = pathlib.PurePosixPath("community") if doc.parent.name == "community" else pathlib.PurePosixPath(".")
        for link in re.findall(r"\]\((?!https?:)([^)#]+)\)", doc.read_text(encoding="utf-8")):
            path = str(at / link)
            assert (ROOT / path).is_file() or (top / path).is_file(), f"{doc.name}: {link}"


def test_the_workflows_use_no_secret_and_only_pinned_actions():
    """The private one, and the public one under its name here or there."""
    found = [p for p in (ROOT / ".github/workflows/community.yml", *(folder / f"{name}.yml" for name in ("checks", "release")
             for folder in (ROOT / "community/public", ROOT / ".github/workflows"))) if p.exists()]
    assert found
    pins = {}
    for path in found:
        text = path.read_text(encoding="utf-8")
        used = re.findall(r"uses:\s*(\S+)", text)
        assert used and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}|\./\.github/workflows/checks\.yml", u) for u in used), used
        assert "secrets." not in text and "continue-on-error" not in text and "pull_request_target" not in text
        assert re.search(r"^permissions:\n  contents: read\n\n", text, re.M)
        # only the job that makes the draft of a release may write, and it runs nothing of the repository
        writes = text[text.index("\n  draft:\n"):] if path.name == "release.yml" else ""
        assert ": write" not in text.removesuffix(writes) and "checkout@" not in writes and "npm " not in writes
        for u in used:
            pins.setdefault(u.split("@")[0], set()).add(u)
    assert [k for k, v in pins.items() if len(v) > 1] == []


def test_the_public_readme_covers_every_module_that_sends_to_p34():
    callers = {p.name for p in (ROOT / "bizbuilder").glob("*.py")
               if re.search(r"(?<!def )\bbase_url\(", p.read_text(encoding="utf-8"))}
    assert callers == {"p34.py", "goods_check.py", "forecast.py", "p34_columns.py"}, \
        "a new call to P34: say what it sends under 'What leaves your computer' (community/public/README.md), then here"
    public = RELEASE.parent / "public"                       # (in the published tree it is the root)
    text = ((public if public.exists() else ROOT) / "README.md").read_text(encoding="utf-8")
    assert "a sample of the business's items" in text and "asks P34 for a forecast" in text \
        and "asks P34 whether they help" in text
