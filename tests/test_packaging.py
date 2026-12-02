from __future__ import annotations

import json
import os
import posixpath
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import unicodedata
import zipfile
from email.parser import BytesParser
from importlib.metadata import entry_points
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from comictalker import get_talkers

from comictagger_jp_talker import __version__


@pytest.mark.parametrize(
    "invalid",
    [
        "entry_group",
        "purelib",
        "version",
        "entry_name",
        "entry_value",
        "missing",
        "duplicate",
        "conflict",
        "duplicate_member",
        "malformed_version",
        "filename_version",
        "duplicate_name",
    ],
)
def test_zip_builder_rejects_mismatched_wheel_metadata(tmp_path, invalid):
    package_version = "0.bad" if invalid == "malformed_version" else "0.4.0"
    file_version = "0.3.0" if invalid == "filename_version" else package_version
    wheel = tmp_path / f"comictagger_jp_talker-{file_version}-py3-none-any.whl"
    prefix = f"comictagger_jp_talker-{package_version}.dist-info/"
    group = "console_scripts" if invalid == "entry_group" else "comictagger.talker"
    version = "0.3.0" if invalid == "version" else package_version
    purelib = "false\nComment: Root-Is-Purelib: true" if invalid == "purelib" else "true"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(prefix + "WHEEL", f"Wheel-Version: 1.0\nRoot-Is-Purelib: {purelib}\n")
        name_header = "Name: comictagger-jp-talker\n"
        archive.writestr(
            prefix + "METADATA",
            name_header * (2 if invalid == "duplicate_name" else 1) + f"Version: {version}\n",
        )
        name = "jpbooks_other" if invalid == "entry_name" else "jpbooks"
        target = (
            "different:Talker"
            if invalid == "entry_value"
            else "comictagger_jp_talker.talker:JapaneseBooksTalker"
        )
        entry = f"{name} = {target}\n"
        if invalid in ("duplicate", "conflict"):
            entry += "jpbooks = different:Talker\n" if invalid == "conflict" else entry
        if invalid == "duplicate_member":
            archive.writestr(prefix + "entry_points.txt", "[console_scripts]\n" + entry)
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr(prefix + "entry_points.txt", f"[{group}]\n" + entry)
        elif invalid != "missing":
            archive.writestr(prefix + "entry_points.txt", f"[{group}]\n" + entry)
    build_plugin = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build_plugin.py"))[
        "build_plugin"
    ]
    with pytest.raises(ValueError):
        build_plugin(wheel)
    assert not list(tmp_path.glob("*.zip"))


def _markdown_anchors(body):
    anchors = set(re.findall(r'<a\s+id=["\']([^"\']+)', body, re.IGNORECASE))
    counts = {}
    fenced = False
    for line in body.splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            fenced = not fenced
            continue
        match = None if fenced else re.match(r"^#{1,6}\s+(.*?)\s*#*$", line)
        if not match:
            continue
        title = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", match.group(1)).lower()
        title = "".join(c for c in title if c in "-_ " or unicodedata.category(c)[0] not in "PS")
        slug = re.sub(r"\s", "-", title)
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        anchors.add(slug if not count else f"{slug}-{count}")
    return anchors


def _assert_public_markdown_links(archive):
    members = archive.getmembers()
    prefix = members[0].name.split("/", 1)[0] + "/"
    paths = {m.name[len(prefix) :].rstrip("/") for m in members if m.name.startswith(prefix)}
    files = {
        m.name[len(prefix) :]: archive.extractfile(m).read().decode("utf-8")
        for m in members
        if m.isfile() and m.name.startswith(prefix) and m.name.endswith(".md")
    }
    broken = []
    for name, body in files.items():
        fenced = False
        for number, line in enumerate(body.splitlines(), 1):
            if re.match(r"^\s*(```|~~~)", line):
                fenced = not fenced
                continue
            if fenced:
                continue
            for match in re.finditer(r"!?\[[^\]]+\]\(([^)]+)\)", line):
                raw = match.group(1).strip().split(" ", 1)[0].strip("<>")
                target = urlsplit(raw)
                if target.scheme or target.netloc or target.path.startswith("/"):
                    continue
                path = unquote(target.path)
                path = posixpath.normpath(posixpath.join(posixpath.dirname(name), path)) if path else name
                anchor = unquote(target.fragment)
                if path not in paths:
                    broken.append(f"{name}:{number}: {raw}")
                elif anchor and path in files and not re.fullmatch(r"L\d+(?:-L\d+)?", anchor):
                    if anchor not in _markdown_anchors(files[path]):
                        broken.append(f"{name}:{number}: {raw}")
    assert not broken, "Broken relative Markdown links:\n" + "\n".join(broken)


def test_installed_entry_point(tmp_path):
    entries = entry_points(group="comictagger.talker")
    plugin = next(ep for ep in entries if ep.name == "jpbooks")
    assert plugin.load().name == "Japanese Books"
    talkers, _ = get_talkers("1.6.0b9", tmp_path)
    assert talkers["jpbooks"].name == "Japanese Books"


def test_post_build_checks_fail_when_distributions_are_missing(tmp_path):
    # Run the actual checks against an empty project root, even on a machine with dist/.
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copyfile(__file__, tests / "test_packaging.py")
    nodes = [
        "test_sdist_contains_imprint_fixture_and_its_source",
        "test_built_wheel_report_api_and_entry_points",
        "test_built_zip_in_isolated_host",
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--basetemp",
            str(tmp_path / "child-tmp"),
            *(f"tests/test_packaging.py::{node}" for node in nodes),
        ],
        cwd=tmp_path,
        env={**os.environ, "JPBOOKS_REQUIRE_BUILT_ARTIFACTS": "1"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    for name in (
        f"comictagger_jp_talker-{__version__}.tar.gz",
        f"comictagger_jp_talker-{__version__}-py3-none-any.whl",
        f"jpbooks_talker-plugin-{__version__}.zip",
    ):
        assert f"Missing required distribution: {name}" in result.stdout


def _built_artifact(root: Path, name: str) -> Path:
    path = root / "dist" / name
    if not path.is_file():
        if os.environ.get("JPBOOKS_REQUIRE_BUILT_ARTIFACTS") == "1":
            pytest.fail(f"Missing required distribution: {name}")
        pytest.skip(f"Build {name} first")
    return path


def test_sdist_contains_imprint_fixture_and_its_source():
    root = Path(__file__).resolve().parents[1]
    artifact = _built_artifact(root, f"comictagger_jp_talker-{__version__}.tar.gz")
    prefix = f"comictagger_jp_talker-{__version__}/"
    with tarfile.open(artifact) as archive:
        production = tuple((root / "comictagger_jp_talker").rglob("*.py"))
        assert {prefix + p.relative_to(root).as_posix() for p in production} == {
            n
            for n in archive.getnames()
            if n.startswith(prefix + "comictagger_jp_talker/") and n.endswith(".py")
        }
        for path in (
            *(p.relative_to(root).as_posix() for p in production),
            "pyproject.toml",
            "scripts/build_plugin.py",
            ".github/workflows/test.yml",
            ".github/workflows/release.yml",
            "comictagger_jp_talker/imprint_candidates.py",
            "comictagger_jp_talker/acquisition.py",
            "comictagger_jp_talker/sources/madb_acquisition.py",
            "comictagger_jp_talker/linked_acquisition.py",
            "comictagger_jp_talker/linkage.py",
            "comictagger_jp_talker/metadata_supplement.py",
            "comictagger_jp_talker/series_supplement_policy.py",
            "comictagger_jp_talker/series_supplement.py",
            "comictagger_jp_talker/talker.py",
            "tests/test_madb_acquisition.py",
            "tests/test_linkage_evidence.py",
            "tests/fixtures/linkage_evidence_baseline.json",
            "tests/test_metadata_supplement.py",
            "tests/fixtures/metadata_supplement_baseline.json",
            "tests/test_imprint_candidates.py",
            "tests/test_imprint_report.py",
            "tests/test_imprint_diagnostics.py",
            "docs/phase2c2c_imprint_diagnostics.md",
            "docs/phase2c2c_imprint_distribution_r3.md",
            "docs/validation.md",
            "tests/fixtures/madb/imprint_measured.json",
            "docs/research/madb/evidence.json",
            "docs/research/madb/imprint_evidence.json",
            "docs/research/madb/queries/isbn_exact.rq",
        ):
            member = archive.extractfile(prefix + path)
            assert member is not None
            assert member.read() == (root / path).read_bytes()


def test_sdist_excludes_local_reports_even_if_present(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = tmp_path / "source"
    shutil.copytree(
        root,
        source,
        ignore=shutil.ignore_patterns(
            ".git",
            ".venv",
            ".tools",
            ".research",
            ".pytest_cache",
            ".ruff_cache",
            "__pycache__",
            "*.egg-info",
            "build",
            "dist",
        ),
    )
    local_reports = (
        "docs/madb-ndl-publisher-comparison-research.md",
        "docs/publisher-shadow-p2-verification.md",
        "docs/validation_history.md",
        "docs/research.md",
        "docs/ndl_http_diagnostics_i1.md",
        "docs/future-local-investigation.md",
        "docs/research/madb/future-local-investigation.md",
    )
    for name in local_reports:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Local report sentinel.\n", encoding="utf-8")

    output = tmp_path / "artifacts"
    result = subprocess.run(
        [sys.executable, "-m", "build", "--sdist", "--no-isolation", "--outdir", str(output)],
        cwd=source,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    (artifact,) = output.glob("*.tar.gz")
    with tarfile.open(artifact) as archive:
        names = {name.split("/", 1)[1] for name in archive.getnames() if "/" in name}
        _assert_public_markdown_links(archive)
    assert names.isdisjoint(local_reports)
    assert {
        "docs/validation.md",
        "docs/phase2c2c_imprint_distribution_r3.md",
        "docs/research/madb/imprint_evidence.json",
        "tests/fixtures/madb/imprint_measured.json",
    } <= names


def test_built_wheel_report_api_and_entry_points(tmp_path):
    root = Path(__file__).resolve().parents[1]
    artifact = _built_artifact(root, f"comictagger_jp_talker-{__version__}-py3-none-any.whl")
    with zipfile.ZipFile(artifact) as archive:
        metadata = BytesParser().parsebytes(
            archive.read(next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA")))
        )
        assert metadata["Name"] == "comictagger-jp-talker"
        assert metadata["Version"] == __version__
        assert metadata["Requires-Python"] == ">=3.12"
        requirements = metadata.get_all("Requires-Dist")
        assert any(req.startswith("requests") and "2.28" in req and "<3" in req for req in requirements)
        assert any(
            req.startswith("comictagger") and "1.6.0b9" in req and "<1.7" in req for req in requirements
        )
        paths = tuple((root / "comictagger_jp_talker").rglob("*.py"))
        assert {p.relative_to(root).as_posix() for p in paths} == {
            n for n in archive.namelist() if n.startswith("comictagger_jp_talker/") and n.endswith(".py")
        }
        for path in paths:
            assert archive.read(path.relative_to(root).as_posix()) == path.read_bytes()
        entries = archive.read(next(n for n in archive.namelist() if n.endswith("/entry_points.txt")))
        assert entries.decode().strip() == (
            "[comictagger.talker]\njpbooks = comictagger_jp_talker.talker:JapaneseBooksTalker"
        )
    code = """
import sys
from unittest.mock import patch
import requests
sys.path.insert(0, sys.argv[1])
with patch.object(requests.Session, "__init__", side_effect=AssertionError("No session")):
    from comictagger_jp_talker.imprint_report import describe_imprint_evidence, report_to_json_data
    from comictagger_jp_talker.linkage import acquire_linked_record_evidence
    from comictagger_jp_talker.models import BookRecord
    assert ".whl" in describe_imprint_evidence.__code__.co_filename
    evidence = acquire_linked_record_evidence(BookRecord("test", "Title"), object())
    data = report_to_json_data(describe_imprint_evidence(evidence))
    assert data["schema_version"] == "imprint-report-v1"
    assert data["apply_allowed"] is data["writes_performed"] is False
"""
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-c", code, str(artifact)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "mode", ["help", "version", "text", "json", "json_ascii", "text_ascii", "broken_pipe", "interrupt"]
)
def test_built_wheel_diagnostics_module_in_isolated_process(tmp_path, mode):
    root = Path(__file__).resolve().parents[1]
    artifact = _built_artifact(root, f"comictagger_jp_talker-{__version__}-py3-none-any.whl")
    code = r"""
import contextlib
import io
import json
import logging
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch
import requests
artifact, fixture_root, cache, mode = sys.argv[1:]
sys.path.insert(0, artifact)
import comictagger_jp_talker
assert ".whl" in comictagger_jp_talker.__file__
from comictagger_jp_talker.sources import ndl, madb
assert ".whl" in ndl.NDLSource.get.__code__.co_filename
assert ".whl" in madb.MADBSource.get_for_series_linkage.__code__.co_filename
# The module's default cache remains outside host history, inside this test's sandbox.
os.environ["LOCALAPPDATA"] = cache
os.environ["XDG_CACHE_HOME"] = cache
fixture_root = Path(fixture_root)
ndl_body = (fixture_root / "ndl.xml").read_bytes().replace(b"4-88594-287-X", b"9784592880714")
calls = {"ndl": 0, "madb": 0, "close": 0}
def get(session, url, **kwargs):
    assert url == ndl.ENDPOINT and kwargs["timeout"] == (5, 60)
    calls["ndl"] += 1
    response = requests.Response()
    response.status_code = 200
    response._content = ndl_body
    return response
def post(session, url, **kwargs):
    assert url == madb.ENDPOINT and kwargs["timeout"] == (5, 30)
    calls["madb"] += 1
    if mode == "interrupt":
        raise KeyboardInterrupt()
    q = kwargs["data"]["query"]
    if q.startswith("PREFIX"):
        name = "single"
    elif "/M1>" in q:
        name = "book"
    else:
        assert "/C1>" in q, "Agent/Holding details must not be fetched"
        name = "series"
    body = (fixture_root / "madb" / (name + ".json")).read_bytes()
    data = json.loads(body)
    # Inject adversarial external raw Unicode into an actual source/parser path.
    if name == "book":
        data["results"]["bindings"].append({
            "p": {"type": "uri", "value": "https://schema.org/brand"},
            "o": {"type": "literal", "value": " 日本語𠮷📚\r\n\t\u001b[31m\u202e　 "},
        })
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/sparql-results+json"
    response.raw = io.BytesIO(json.dumps(data).encode())
    logging.getLogger("comictagger_jp_talker.sources.madb").critical("must not reach stdout")
    return response
original_close = requests.Session.close
def close(session):
    calls["close"] += 1
    original_close(session)
logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))
if mode in ("json_ascii", "text_ascii"):
    sys.stdout.reconfigure(encoding="ascii", errors="strict")
if mode == "broken_pipe":
    reader, writer = os.pipe()
    os.close(reader)
    # A buffered broken stream exercises both main's flush and final shutdown.
    sys.stdout = io.TextIOWrapper(os.fdopen(writer, "wb"), encoding="utf-8")
sys.argv = ["comictagger_jp_talker.imprint_diagnostics"]
if mode in ("help", "version"):
    sys.argv += ["--" + mode]
else:
    sys.argv += ["--ndl-id", "R100000002-Itest001", "--allow-network", "--format",
                 "text" if mode.startswith("text") else "json"]
with patch.object(requests.Session, "request", side_effect=AssertionError("No real HTTP")), \
     patch.object(requests.Session, "get", get), \
     patch.object(requests.Session, "post", post), \
     patch.object(requests.Session, "close", close), \
     patch.object(ndl._LIMITER, "ratelimit", lambda *a, **kw: contextlib.nullcontext()), \
     patch.object(madb._LIMITER, "ratelimit", lambda *a, **kw: contextlib.nullcontext()):
    try:
        runpy.run_module("comictagger_jp_talker.imprint_diagnostics", run_name="__main__")
    except SystemExit as exc:
        expected = 4 if mode in ("text_ascii", "broken_pipe") else 130 if mode == "interrupt" else 0
        assert exc.code == expected, exc.code
        if mode in ("help", "version"):
            assert calls == {"ndl": 0, "madb": 0, "close": 0}
        else:
            assert calls == {"ndl": 1, "madb": 1 if mode == "interrupt" else 3, "close": 2}, calls
        raise
"""
    target = tmp_path / "stdout.txt"
    with target.open("wb") as stdout:
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-I",
                "-c",
                code,
                str(artifact),
                str(root / "tests/fixtures"),
                str(tmp_path / "cache"),
                mode,
            ],
            cwd=tmp_path,
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=30,
        )
    expected_code = 4 if mode in ("text_ascii", "broken_pipe") else 130 if mode == "interrupt" else 0
    assert result.returncode == expected_code, result.stderr.decode("utf-8")
    output = target.read_text(encoding="utf-8")
    if mode.startswith("json"):
        data = json.loads(output)
        assert data["schema_version"] == "imprint-report-v1"
        assert data["apply_allowed"] is data["writes_performed"] is False
        terms = data["books"][0]["evaluation"]["comparison"]["classification"]["terms"]
        assert any(
            t["candidate"]["evidence"]["raw_value"]["value"] == " 日本語𠮷📚\r\n\t\u001b[31m\u202e　 "
            for t in terms
        )
        assert not result.stderr
    elif mode == "text":
        assert "日本語𠮷📚" in output and "Existing Imprint: not assessed" in output
        assert "\x1b" not in output and "\u202e" not in output and not result.stderr
    elif mode in ("help", "version"):
        assert "--allow-network" in output if mode == "help" else output.strip() == "0.4.0"
        assert not result.stderr
    else:
        assert result.stderr and "Imprint diagnostics error" in result.stderr.decode("utf-8")


def test_built_zip_in_isolated_host(tmp_path):
    root = Path(__file__).resolve().parents[1]
    artifact = _built_artifact(root, f"jpbooks_talker-plugin-{__version__}.zip")
    if os.environ.get("JPBOOKS_REQUIRE_BUILT_ARTIFACTS") == "1":
        wheel = _built_artifact(root, f"comictagger_jp_talker-{__version__}-py3-none-any.whl")
        assert artifact.read_bytes() == wheel.read_bytes()
    # Verify all production Python, not just the new imports or a stale ZIP name.
    with zipfile.ZipFile(artifact) as archive:
        paths = tuple((root / "comictagger_jp_talker").rglob("*.py"))
        assert {p.relative_to(root).as_posix() for p in paths} == {
            n for n in archive.namelist() if n.startswith("comictagger_jp_talker/") and n.endswith(".py")
        }
        for path in paths:
            assert archive.read(path.relative_to(root).as_posix()) == path.read_bytes()
    # Separate process: evict an editable install, load actual ZIP, then let the host
    # remove its temporary sys.path entries. Exercise fetch AFTER loader cleanup.
    code = """
import sys
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
import requests
from comictaggerlib.ctsettings.plugin_finder import find_plugins
from comictalker import get_talkers
artifact, cache, fixture = map(Path, sys.argv[1:])
plugins = find_plugins(artifact.parent)
plugin = next(p for p in plugins.talkers if p.plugin.path == artifact)
assert plugin.obj.name == "Japanese Books"
assert ".zip" in plugin.obj.__init__.__code__.co_filename
assert str(artifact) not in sys.path
talkers, _ = get_talkers("1.6.0b9", cache, [plugin.obj])
talker = talkers["jpbooks"]
assert talker.madb_series_supplement is False
response = requests.Response()
response.status_code = 200
root = ET.fromstring(fixture.read_bytes())
for bib in root.iter("{http://ndl.go.jp/dcndl/terms/}BibResource"):
    for abstract in bib.findall("{http://purl.org/dc/terms/}abstract"):
        bib.remove(abstract)
    if bib.find("{http://purl.org/dc/terms/}title") is not None:
        bib.find("{http://purl.org/dc/terms/}title").text += " (副題)"
        for volume in bib.findall(
            "{http://ndl.go.jp/dcndl/terms/}volume/"
            "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}Description/"
            "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}value"
        ):
            volume.text += " (副題)"
        ET.SubElement(bib, "{http://purl.org/dc/elements/1.1/}creator").text = "ねことうふ [著]"
        ET.SubElement(bib, "{http://purl.org/dc/elements/1.1/}creator").text = "監修者 [監修]"
response._content = ET.tostring(root)
for item in root.iter("{http://ndl.go.jp/dcndl/terms/}Item"):
    ET.SubElement(item, "{http://purl.org/dc/terms/}format").text = "EPUB"
    ET.SubElement(item, "{http://purl.org/dc/terms/}issued").text = "2026-03-15"
digital_response = ET.tostring(root)
summary_calls = []
summary_status = 200
def get(session, url, **kwargs):
    if url.endswith("/api/bib/external/search"):
        summary_calls.append(kwargs["params"]["f-token"])
        detail = requests.Response()
        detail.status_code = summary_status
        detail.headers["Retry-After"] = "120"
        detail._content = json.dumps({"hit": 1, "list": [{
            "id": "R100000002-Itest001", "items": [{"id": "returned-id", "meta": {
                "k39022": [{"v": "紙"}], "t35200": [{"v": "Paper summary from JSON"}]
            }}]
        }]}).encode()
        return detail
    return response
with patch.object(requests.Session, "get", get), patch.object(
    requests.Session, "post", side_effect=AssertionError("Normal ZIP lookup must not access MADB")
):
    candidates = talker.search_for_series("488594287X")
    assert len(candidates) == 1
    assert not candidates[0].aliases
    assert talker.fetch_series(candidates[0].id).id == candidates[0].id
    assert talker.fetch_issues_in_series(candidates[0].id)
    assert talker.fetch_issues_by_series_issue_num_and_year([candidates[0].id], "74", 2025)
    assert not summary_calls
    # Test optional 429 with a separate cold summary cache inside the built ZIP.
    failure_talker = plugin.obj("1.6.0b9", cache / "summary-429")
    summary_status = 429
    assert failure_talker.fetch_series(candidates[0].id).id == candidates[0].id
    assert not summary_calls
    base = failure_talker.fetch_comic_data(series_id=candidates[0].id)
    assert base.gtin == "9784885942877" and base.title and base.series
    assert base.description is None
    assert len(summary_calls) == 1
    assert failure_talker.fetch_comic_data(series_id=candidates[0].id) == base
    assert len(summary_calls) == 1
    assert not (failure_talker.cache_folder / "jpbooks/latest-error.txt").exists()
    failure_talker.source.session.close()
    failure_talker.source.cache.close()
    summary_calls.clear()
    summary_status = 200
    md = talker.fetch_comic_data(series_id=candidates[0].id, issue_number="74")
    assert len(summary_calls) == 1
    assert md.gtin == "9784885942877"
    assert any(c.person == "ねことうふ" and c.role == "Writer" for c in md.credits)
    assert any(c.person == "監修者" and c.role == "Other" for c in md.credits)
    assert "ねことうふ [著]" in md.notes
    assert md.series == "架空の漫画・髙﨑𠮷野〜旅―（新版）"
    assert md.title == "架空の漫画・髙﨑𠮷野〜旅―（新版）. ７４ (副題)"
    assert "NDL 巻次（原データ）: ７４ (副題)" in md.notes
    assert "巻番号の不一致" not in md.notes
    assert "NDL シリーズ表記（原データ）: 架空の漫画" in md.notes
    assert md.description == "Paper summary from JSON"
    assert talker.fetch_issues_by_series_issue_num_and_year([md.series_id], "74", 2025)
    talker.volume_output = "volume"
    volume_md = talker.fetch_comic_data(series_id=md.series_id, issue_number="74")
    assert volume_md.volume == 74 and volume_md.issue is None
    matches = talker.fetch_issues_by_series_issue_num_and_year([md.series_id], "74", 2025)
    assert len(matches) == 1 and matches[0].volume == 74 and matches[0].issue is None
    response._content = digital_response
    talker.search_for_series("488594287X", refresh_cache=True)
    digital_md = talker.fetch_comic_data(issue_id=md.issue_id)
    assert (digital_md.year, digital_md.month, digital_md.day) == (2026, 3, 15)
    talker.date_source = "bibliographic"
    paper_md = talker.fetch_comic_data(issue_id=md.issue_id)
    assert (paper_md.year, paper_md.month, paper_md.day) == (2025, 11, 19)
    response._content = b'''<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/">
<diagnostics><diagnostic xmlns="http://www.loc.gov/zing/srw/diagnostic/">
<uri>info:srw/diagnostic/1/1</uri><message>Record does not exist</message>
</diagnostic></diagnostics></searchRetrieveResponse>'''
    assert talker.search_for_series("9784088528113") == []
    from comictalker.comictalker import TalkerDataError
    try:
        talker.search_for_series("ISBN: invalid")
    except TalkerDataError as error:
        assert "Ctrl+C" in str(error)
        assert (cache / "jpbooks/latest-error.txt").is_file()
    else:
        raise AssertionError("Expected invalid ISBN error")
# Exercise the actual ZIP's opt-in path after the host has restored sys.path.
import contextlib
import io
from dataclasses import asdict
from unittest.mock import Mock
adapter_globals = talker.fetch_comic_data.__wrapped__.__globals__
mapper = adapter_globals["to_metadata"]
supplement = adapter_globals["supplement_metadata"]
assert ".zip" in supplement.__code__.co_filename
assert ".zip" in supplement.__globals__["apply_series_supplement"].__code__.co_filename
record_type = mapper.__globals__["BookRecord"]
madb_type = supplement.__globals__["MADBSource"]
assert ".zip" in madb_type.get_for_series_linkage.__code__.co_filename
limiter = madb_type._request.__globals__["_LIMITER"]
schema = "https://schema.org/"
namespace = "https://mediaarts-db.artmuseums.go.jp/id/"
ndl = record_type(
    "R100000002-Itest001", "", "https://ndlsearch.ndl.go.jp/books/R100000002-Itest001",
    isbns=["9784885942877"], volumes=["1"], publishers=["NDL publisher"],
    responsibilities=["著者 [著]"], abstracts=["NDL summary"], issued=["2025-11-19"],
    languages=["jpn"], subjects=["NDL subject"], series_titles=["NDL imprint"],
)
def term(value, kind="literal", language=None):
    result = {"type": kind, "value": value}
    if language:
        result["xml:lang"] = language
    return result
def resource(identifier, kind, fields):
    fields = [
        ("http://www.w3.org/1999/02/22-rdf-syntax-ns#type",
         term("https://mediaarts-db.artmuseums.go.jp/data/class#" + kind, "uri")),
        (schema + "identifier", term(identifier)), *fields
    ]
    return {"head": {"vars": ["p", "o"]}, "results": {"bindings": [
        {"p": term(p, "uri"), "o": o} for p, o in fields
    ]}}
for direct in (False, True):
    talker.parse_settings({"jpbooks_madb_series_supplement": True})
    calls = []
    def post(session, url, **kwargs):
        calls.append(kwargs["data"]["query"])
        assert url == "https://mediaarts-db.artmuseums.go.jp/sparql"
        query = kwargs["data"]["query"]
        if "SELECT DISTINCT" in query:
            payload = {"head": {"vars": ["book", "identifier", "isbn"]}, "results": {"bindings": [
                {"book": term(namespace + "M1", "uri"), "isbn": term(ndl.isbns[0])}
            ]}}
        elif "/M1>" in query:
            fields = [(schema + "isbn", term(ndl.isbns[0])),
                      (schema + "isPartOf", term(namespace + "C1", "uri")),
                      ("http://purl.org/dc/terms/creator", term(namespace + "C2", "uri")),
                      ("http://purl.org/dc/terms/publisher", term(namespace + "C3", "uri")),
                      (schema + "provider", term("https://mediaarts-db.artmuseums.go.jp/ref/S1", "uri"))]
            if direct:
                fields.append(("https://mediaarts-db.artmuseums.go.jp/data/property#dataUrl", term(ndl.url)))
            payload = resource("M1", "MangaBook", fields)
        else:
            assert "/C1>" in query, "Agent/Holding must not be requested"
            payload = resource("C1", "MangaBookSeries", [
                (schema + "name", term("作品名", language="ja")),
                (schema + "name", term("サクヒンメイ", language="ja-hrkt")),
            ])
        value = requests.Response()
        value.status_code = 200
        value.headers["Content-Type"] = "application/sparql-results+json"
        value.raw = io.BytesIO(json.dumps(payload).encode())
        return value
    # New cache per confidence case so each exercises discovery + Book + Series.
    talker.cache_folder = cache / ("exact" if direct else "strong")
    with patch.object(requests.Session, "request", side_effect=AssertionError("Mock HTTP only")), \
         patch.object(requests.Session, "post", post), \
         patch.object(limiter, "ratelimit", lambda *a, **kw: contextlib.nullcontext()), \
         patch.object(talker.source, "get", Mock(return_value=ndl)):
        baseline = mapper(ndl)
        output = talker.fetch_comic_data(issue_id=ndl.id)
        assert output.series == "作品名"
        assert {k for k, v in asdict(baseline).items() if asdict(output)[k] != v} == {"series", "notes"}
        assert "MADB 照合: " + ("exact" if direct else "strong") in output.notes
        assert len(calls) == 3
        assert not any("/C2>" in q or "/C3>" in q or "/ref/S1>" in q for q in calls)
        assert talker.fetch_comic_data(issue_id=ndl.id) == output
        assert len(calls) == 3
        core = supplement.__globals__["acquire_linked_record_evidence"]
        assert ".zip" in core.__code__.co_filename
        snapshot_type = core.__globals__["NDLInputSnapshot"]
        assert ".zip" in snapshot_type.from_record.__func__.__code__.co_filename
        with madb_type(talker.cache_folder) as shared_source:
            shared = core(ndl, shared_source)
        assert len(calls) == 3
        assert shared.acquisition_context.discovery.state.value == "complete"
        assert shared.acquisition_context.books[0].bundle is shared.bundles[0]
        assert shared.acquisition_context.books[0].acquisition.value is shared.bundles[0]
        assert len(shared.acquisition_context.traces) == 2
        assert shared.acquisition_context.books[0].context.agents.value == "not_requested"
print("ZIP: beta.9 load, default OFF, summary-free candidates, summary 429 fail-open, "
      "exact/strong lightweight supplement, Agent/Holding zero passed")
"""
    # Use a separate isolated process: the host restores module search paths and
    # can discover installed entry points, so a later import there could silently
    # test the editable install. Do not preload optional modules into the host test.
    linkage_code = """
import sys
from unittest.mock import patch
import requests
sys.path.insert(0, sys.argv[1])
with patch.object(requests.Session, "request", side_effect=AssertionError("No import-time network")):
    from comictagger_jp_talker.imprint_candidates import (
        AcquisitionContext, classify_imprint_terms, compare_imprint_candidates,
        evaluate_imprint_eligibility, extract_imprint_evidence,
    )
    assert ".zip" in evaluate_imprint_eligibility.__code__.co_filename
    assert AcquisitionContext().discovery.value == "not_requested"
    from comictagger_jp_talker.acquisition import AcquisitionContext as NeutralContext
    assert AcquisitionContext is NeutralContext
    from comictagger_jp_talker.linkage import (
        LinkageResult, LinkageStatus, RecordMatch, compare_candidates, acquire_linked_record_evidence,
    )
    from comictagger_jp_talker.linked_acquisition import NDLInputSnapshot
    from comictagger_jp_talker.metadata_supplement import supplement_metadata
    from comictagger_jp_talker.series_supplement import supplement_series, apply_series_supplement
    from comictagger_jp_talker.series_supplement_policy import apply_series_supplement as policy
    assert apply_series_supplement is policy
    assert ".zip" in supplement_metadata.__code__.co_filename
    assert supplement_series.__globals__["supplement_metadata"] is supplement_metadata
    from comictagger_jp_talker.provenance import FieldEvidence, SeriesComparison
    from comictagger_jp_talker.models import BookRecord
    assert ".zip" in compare_candidates.__code__.co_filename
    assert compare_candidates(BookRecord("test", "Title"), []).status == LinkageStatus.UNMATCHED
    assert ".zip" in acquire_linked_record_evidence.__code__.co_filename
    no_isbn = acquire_linked_record_evidence(BookRecord("test", "Title"), object())
    assert no_isbn.bundles == () and no_isbn.acquisition_context.discovery.state.value == "not_requested"
    from comictagger_jp_talker.imprint_report import describe_imprint_evidence, report_to_json_data
    assert ".zip" in describe_imprint_evidence.__code__.co_filename
    report = report_to_json_data(describe_imprint_evidence(no_isbn))
    assert report["schema_version"] == "imprint-report-v1"
    assert report["authority_state"] == report["archive_state"] == "not_supplied"
    assert report["writes_performed"] is report["apply_allowed"] is False
print("ZIP: optional linkage API imported and evaluated without network")
import contextlib
import io
from pathlib import Path
from comictagger_jp_talker.sources.madb import MADBSource, _LIMITER
from comictagger_jp_talker.acquisition import AcquisitionReason
body = (Path(sys.argv[3]).parent / "madb" / "book_without_series.json").read_bytes()
reply = requests.Response()
reply.status_code = 200
reply.headers["Content-Type"] = "application/sparql-results+json"
reply.raw = io.BytesIO(body)
with MADBSource(Path(sys.argv[2]) / "trace") as source, \
     patch.object(source.session, "post", return_value=reply) as post, \
     patch.object(_LIMITER, "ratelimit", lambda *a, **kw: contextlib.nullcontext()):
    result = source._get_with_trace("M1", series_only=True)
    assert result.error is None and result.value.book.id == "M1"
    assert result.context.relations.value == "not_related"
    assert ".zip" in source._get_with_trace.__code__.co_filename
    warm = source._get_with_trace("M1", series_only=True)
    assert warm.value == result.value and post.call_count == 1
    assert any(e.reason == AcquisitionReason.CACHE_HIT for e in warm.trace.events)
print("ZIP: source trace, neutral type re-export and warm cache passed")
"""
    env = dict(os.environ, PYTHONUTF8="1")
    for snippet in (linkage_code, code):
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-I",
                "-c",
                snippet,
                str(artifact),
                str(tmp_path),
                str(root / "tests/fixtures/ndl.xml"),
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
