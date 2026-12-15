import os

import pytest

from mealie_bulk_scan_importer import cli, extract, upload
from mealie_bulk_scan_importer.store import open_run


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "scans").mkdir()
    return tmp_path / "scans"


def run_cli(*args) -> object:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([str(a) for a in args])
    return exit_info.value.code


def test_extract_without_a_tag_stops(folder):
    assert "--tag" in run_cli("extract", folder)


def test_extract_passes_the_options_on(folder, monkeypatch):
    seen = {}
    monkeypatch.setattr(extract, "extract", lambda run, **kw: seen.update(kw, tag=run.tag, cookbook=run.cookbook))
    assert run_cli("extract", folder, "--tag", "Rose", "--limit", "5", "--no-join") == 0
    assert (seen["tag"], seen["cookbook"], seen["limit"], seen["join"]) == ("Rose", "Rose", 5, False)


def test_review_and_upload_need_a_read_folder(folder):
    assert "Run extract first" in run_cli("review", folder)
    assert "Run extract first" in run_cli("upload", folder)


def test_upload_names_the_missing_settings(folder):
    open_run(folder, tag="Rose", create=True)
    message = run_cli("upload", folder)
    assert "MEALIE_URL" in message and "MEALIE_TOKEN" in message


def test_upload_exit_code_shows_failures(folder, monkeypatch):
    open_run(folder, tag="Rose", create=True)
    monkeypatch.setenv("MEALIE_URL", "https://mealie.example.com")
    monkeypatch.setenv("MEALIE_TOKEN", "token")

    class Result:
        failed = 1

    monkeypatch.setattr(upload, "upload", lambda *a, **kw: Result)
    assert run_cli("upload", folder) == 1


def test_env_file_fills_gaps_only(tmp_path, monkeypatch):
    path = tmp_path / "x.env"
    path.write_text("# note\nexport MEALIE_URL='https://a.example'\nMEALIE_TOKEN=from-file\nANTHROPIC_API_KEY=\n",
                    encoding="utf-8")
    monkeypatch.setenv("MEALIE_TOKEN", "from-env")
    monkeypatch.setenv("MEALIE_URL", "")
    cli.load_env(path)
    assert os.environ["MEALIE_URL"] == "https://a.example"
    assert os.environ["MEALIE_TOKEN"] == "from-env"
    assert "ANTHROPIC_API_KEY" not in os.environ
