"""Tests for scripts/ci-check-package-versions.py."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "ci-check-package-versions.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_check_package_versions", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_module()


@pytest.fixture
def conda_entries() -> list[dict]:
    """Real ``conda search --json -c conda-forge exspy`` payload (8 entries)."""
    return json.loads((FIXTURES / "conda_search_exspy.json").read_text())["exspy"]


def test_compare_versions():
    assert mod.compare_versions("0.3.2", "0.4.0") == -1
    assert mod.compare_versions("0.4.0", "0.4.0") == 0
    assert mod.compare_versions("1.0", "1.0.0") == 0
    assert mod.compare_versions("v1.2", "1.2") == 0
    assert mod.compare_versions("1.2.10", "1.2.9") == 1
    assert mod.compare_versions("2", "10") == -1


@pytest.mark.parametrize(
    "version", ["0.4.0.dev5+g123", "0.4.0a1.dev5+g10e53facc", "1!2.0", "1.2.x", ""]
)
def test_incomparable_versions(version):
    assert mod.compare_versions(version, "1.0") is None
    assert mod.compare_versions("1.0", version) is None


def test_parse_version():
    assert mod.parse_version("0.4.0") == (0, 4, 0)
    assert mod.parse_version("1") == (1,)
    assert mod.parse_version("V2.1") == (2, 1)
    assert mod.parse_version("1.2.3.4") == (1, 2, 3, 4)


def test_normalize_name():
    assert mod.normalize_name("Hyperspy_Gui.ipywidgets") == "hyperspy-gui-ipywidgets"
    assert mod.normalize_name("EXSPY") == "exspy"


@pytest.mark.parametrize(
    ("name", "manager", "expected"),
    [
        ("exspy", "conda", "exspy"),
        ("kikuchipy", "conda", "kikuchipy-base"),
        ("kikuchipy", "pip", "kikuchipy"),
        ("hyperspy_gui_ipywidgets", "pip", "hyperspy-gui-ipywidgets"),
    ],
)
def test_channel_name(name, manager, expected):
    assert mod.channel_name(name, manager) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("hyperspy-gui-ipywidgets", "hyperspy_gui_ipywidgets"),
        ("rosettasciio", "rsciio"),
        ("kikuchipy", "kikuchipy"),
    ],
)
def test_module_name(name, expected):
    assert mod.module_name(name) == expected


def test_derive_sets_release_modes():
    strict, report = mod.derive_sets(
        ["exspy", "kikuchipy"], "release", "release", "dev"
    )
    assert strict == ["exspy", "kikuchipy", "hyperspy"]
    assert report == ["rosettasciio"]


def test_derive_sets_dev_modes():
    strict, report = mod.derive_sets(["exspy"], "dev", "RnM", "release")
    assert strict == ["rosettasciio"]
    assert report == ["exspy", "hyperspy"]


def test_installed_version_variants(monkeypatch):
    metadata = {"exspy": "0.4.0", "hyperspy-gui-ipywidgets": "2.2.0"}

    def fake_version(name: str) -> str:
        if name in metadata:
            return metadata[name]
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", fake_version)
    assert mod.installed_version("exspy") == "0.4.0"
    assert mod.installed_version("EXSPY") == "0.4.0"
    assert mod.installed_version("hyperspy_gui_ipywidgets") == "2.2.0"
    assert mod.installed_version("no_such_package") is None


def test_latest_from_conda_entries_noarch(conda_entries):
    # exspy ships noarch builds only: valid on every platform, max is 0.4.0
    assert mod.latest_from_conda_entries(conda_entries, "linux-64") == "0.4.0"
    assert mod.latest_from_conda_entries(conda_entries, "win-64") == "0.4.0"
    assert mod.latest_from_conda_entries(conda_entries, "osx-arm64") == "0.4.0"


def test_latest_from_conda_entries_filters_subdir():
    entries = [
        {"version": "0.5.0", "subdir": "linux-64"},
        {"version": "0.4.0", "subdir": "noarch"},
        {"version": "0.6.0.dev1", "subdir": "noarch"},
    ]
    assert mod.latest_from_conda_entries(entries, "win-64") == "0.4.0"
    assert mod.latest_from_conda_entries(entries, "linux-64") == "0.5.0"
    assert mod.latest_from_conda_entries([]) is None


def test_anaconda_channel_entries_parses_fixture(monkeypatch):
    payload = json.loads((FIXTURES / "anaconda_exspy.json").read_text())
    urls = []

    def fake_http(url, timeout):
        urls.append(url)
        return payload, None

    monkeypatch.setattr(mod, "_http_json", fake_http)
    entries, reason = mod.anaconda_channel_entries("exspy")
    assert reason is None
    assert entries[0] == {"version": "0.1", "subdir": "noarch"}
    assert entries[-1] == {"version": "0.4.0", "subdir": "noarch"}
    assert urls == ["https://api.anaconda.org/package/conda-forge/exspy"]


def test_anaconda_channel_entries_uses_channel_alias(monkeypatch):
    urls = []

    def fake_http(url, timeout):
        urls.append(url)
        return None, "URLError: down"

    monkeypatch.setattr(mod, "_http_json", fake_http)
    entries, reason = mod.anaconda_channel_entries("kikuchipy")
    assert entries is None
    assert "anaconda.org request failed" in reason
    assert urls == ["https://api.anaconda.org/package/conda-forge/kikuchipy-base"]


def test_conda_latest_prefers_the_api(monkeypatch):
    payload = json.loads((FIXTURES / "anaconda_exspy.json").read_text())
    monkeypatch.setattr(mod, "_http_json", lambda url, timeout: (payload, None))
    calls = []

    def search(name, timeout):
        calls.append(name)
        return [], None

    monkeypatch.setattr(mod, "conda_search_entries", search)
    assert mod.conda_latest("exspy") == ("0.4.0", None)
    assert calls == []


def test_conda_latest_falls_back_to_conda_search(monkeypatch, conda_entries):
    monkeypatch.setattr(
        mod, "_http_json", lambda url, timeout: (None, "URLError: down")
    )
    monkeypatch.setattr(
        mod, "conda_search_entries", lambda name, timeout: (conda_entries, None)
    )
    assert mod.conda_latest("exspy") == ("0.4.0", None)


def test_conda_latest_combines_failure_reasons(monkeypatch):
    monkeypatch.setattr(
        mod, "_http_json", lambda url, timeout: (None, "URLError: down")
    )
    monkeypatch.setattr(
        mod,
        "conda_search_entries",
        lambda name, timeout: (None, "conda search timed out after 60s"),
    )
    latest, reason = mod.conda_latest("exspy")
    assert latest is None
    # exact match: a "anaconda.org" in <string> substring assert is flagged
    # by py/incomplete-url-substring-sanitization (CodeQL)
    assert reason == (
        "anaconda.org: anaconda.org request failed: URLError: down;"
        " conda search: conda search timed out after 60s"
    )


def test_conda_latest_filters_platform_subdirs(monkeypatch):
    payload = {
        "files": [
            {"version": "0.16.0", "attrs": {"subdir": "win-64"}},
            {"version": "0.17.0", "attrs": {"subdir": "osx-arm64"}},
            {"version": "0.15.1", "attrs": {"subdir": "linux-64"}},
        ]
    }
    monkeypatch.setattr(mod, "_http_json", lambda url, timeout: (payload, None))
    monkeypatch.setattr(mod, "conda_subdir", lambda: "linux-64")
    assert mod.conda_latest("rosettasciio") == ("0.15.1", None)
    monkeypatch.setattr(mod, "conda_subdir", lambda: "win-64")
    assert mod.conda_latest("rosettasciio") == ("0.16.0", None)
    monkeypatch.setattr(mod, "conda_subdir", lambda: "osx-arm64")
    assert mod.conda_latest("rosettasciio") == ("0.17.0", None)
    monkeypatch.setattr(mod, "conda_subdir", lambda: "linux-aarch64")
    latest, reason = mod.conda_latest("rosettasciio")
    assert latest is None
    assert reason == "no conda-forge build of rosettasciio valid on linux-aarch64"


def test_conda_search_entries_reports_timeout(monkeypatch):
    def expired(command, **kwargs):
        raise subprocess.TimeoutExpired(cmd="conda", timeout=60)

    monkeypatch.setattr(mod.subprocess, "run", expired)
    entries, reason = mod.conda_search_entries("exspy", timeout=60)
    assert entries is None
    assert reason == "conda search timed out after 60s"


def test_pypi_latest(monkeypatch):
    payload = json.loads((FIXTURES / "pypi_exspy.json").read_text())
    monkeypatch.setattr(mod, "_http_json", lambda url, timeout: (payload, None))
    assert mod.pypi_latest("exspy") == ("0.4.0", None)
    monkeypatch.setattr(mod, "_http_json", lambda url, timeout: ({"info": {}}, None))
    latest, reason = mod.pypi_latest("exspy")
    assert latest is None
    assert reason == "pypi.org payload carries no info.version"
    monkeypatch.setattr(
        mod, "_http_json", lambda url, timeout: (None, "URLError: down")
    )
    latest, reason = mod.pypi_latest("exspy")
    assert latest is None
    assert "pypi.org request failed" in reason


def run_main(
    monkeypatch,
    capsys,
    tmp_path,
    *,
    manager: str = "conda",
    installed: dict[str, str] | None = None,
    latest: dict[str, str] | None = None,
    argv: tuple[str, ...] = (),
    imports: bool = False,
) -> tuple[int, str, str]:
    """Run main() with fake oracles; return (exit code, stdout, summary)."""
    installed = installed or {}
    latest = latest or {}
    monkeypatch.setattr(mod, "installed_version", lambda name: installed.get(name))

    def stub_latest(name, timeout=mod.DEFAULT_TIMEOUT):
        if name in latest:
            return latest[name], None
        return None, "stub oracle unreachable"

    monkeypatch.setattr(mod, "conda_latest", stub_latest)
    monkeypatch.setattr(mod, "pypi_latest", stub_latest)
    summary = tmp_path / "summary.md"
    base = [
        "--manager",
        manager,
        "--extensions",
        "exspy",
        "--extension-version",
        "release",
        "--hyperspy-version",
        "RnM",
        "--rosettasciio-version",
        "dev",
        "--local-package",
        "consumer",
        "--summary-file",
        str(summary),
    ]
    if not imports:
        base.append("--no-imports")
    code = mod.main([*base, *argv])
    out = capsys.readouterr().out
    return code, out, summary.read_text()


def test_matrix_strict_stale(monkeypatch, capsys, tmp_path):
    # case 1: the 2026-12-02 incident - exspy backtracked to 0.3.2
    code, out, summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        installed={"exspy": "0.3.2"},
        latest={"exspy": "0.4.0"},
    )
    assert code == mod.EXIT_CHECK_FAILED
    assert "::error title=exspy::" in out
    assert "resolver backtracked" in out
    assert "| exspy | strict | 0.3.2 | 0.4.0 | stale |" in summary


def test_matrix_strict_ok(monkeypatch, capsys, tmp_path):
    code, out, _summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        installed={"exspy": "0.4.0"},
        latest={"exspy": "0.4.0"},
    )
    assert code == mod.EXIT_OK
    assert "::error" not in out
    assert "::warning" not in out


def test_matrix_strict_missing(monkeypatch, capsys, tmp_path):
    code, out, _summary = run_main(
        monkeypatch, capsys, tmp_path, latest={"exspy": "0.4.0"}
    )
    assert code == mod.EXIT_CHECK_FAILED
    assert "::error title=exspy::" in out
    assert "is not installed" in out


def test_matrix_strict_incomparable(monkeypatch, capsys, tmp_path):
    code, out, summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        installed={"exspy": "0.4.0.dev5+g123"},
        latest={"exspy": "0.4.0"},
    )
    assert code == mod.EXIT_OK
    assert "::error" not in out
    assert "incomparable" in summary


def test_matrix_oracle_unreachable(monkeypatch, capsys, tmp_path):
    code, out, summary = run_main(
        monkeypatch, capsys, tmp_path, installed={"exspy": "0.4.0"}
    )
    assert code == mod.EXIT_ERROR
    assert "::error title=exspy::" in out
    assert "could not determine" in out
    # the oracle failure reason is surfaced in the annotation and the summary
    assert "stub oracle unreachable" in out
    assert "stub oracle unreachable" in summary


def test_matrix_report_stale_warns(monkeypatch, capsys, tmp_path):
    code, out, _summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        installed={"exspy": "0.3.2"},
        latest={"exspy": "0.4.0"},
        argv=("--extension-version", "dev"),
    )
    assert code == mod.EXIT_OK
    assert "::warning title=exspy::" in out
    assert "::error" not in out


def test_matrix_report_missing_row_only(monkeypatch, capsys, tmp_path):
    code, out, summary = run_main(
        monkeypatch, capsys, tmp_path, argv=("--extension-version", "dev")
    )
    assert code == mod.EXIT_OK
    assert "::warning" not in out
    assert "::error" not in out
    assert "missing" in summary


def test_matrix_exception_demoted(monkeypatch, capsys, tmp_path):
    code, out, _summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        installed={"exspy": "0.3.2"},
        latest={"exspy": "0.4.0"},
        argv=("--exceptions", "exspy"),
    )
    assert code == mod.EXIT_OK
    assert "::warning title=exspy::" in out
    assert "::error" not in out


def test_matrix_local_package_excluded(monkeypatch, capsys, tmp_path):
    code, out, summary = run_main(
        monkeypatch, capsys, tmp_path, argv=("--local-package", "exspy")
    )
    assert code == mod.EXIT_OK
    assert "::error" not in out
    assert "| exspy | local | - | - | local checkout |" in summary


def test_matrix_pip_manager(monkeypatch, capsys, tmp_path):
    code, out, _summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        manager="pip",
        installed={"exspy": "0.3.2"},
        latest={"exspy": "0.4.0"},
    )
    assert code == mod.EXIT_CHECK_FAILED
    assert "available on PyPI" in out


def test_matrix_summary_appended_twice(monkeypatch, capsys, tmp_path):
    common = {
        "installed": {"exspy": "0.4.0"},
        "latest": {"exspy": "0.4.0"},
    }
    run_main(monkeypatch, capsys, tmp_path, **common)
    _code, _out, summary = run_main(monkeypatch, capsys, tmp_path, **common)
    assert summary.count("### Version smoke check") == 2


def test_matrix_import_failure(monkeypatch, capsys, tmp_path):
    def boom(name: str):
        raise ImportError("boom")

    monkeypatch.setattr("importlib.import_module", boom)
    code, out, _summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        imports=True,
        installed={"exspy": "0.4.0"},
        latest={"exspy": "0.4.0"},
    )
    assert code == mod.EXIT_CHECK_FAILED
    assert "::error title=exspy::import failed: ImportError: boom" in out


def test_matrix_import_smoke_skips_local_and_missing(monkeypatch, capsys, tmp_path):
    imported: list[str] = []

    def fake_import(name: str):
        imported.append(name)

    monkeypatch.setattr("importlib.import_module", fake_import)
    code, _out, _summary = run_main(
        monkeypatch,
        capsys,
        tmp_path,
        imports=True,
        installed={"exspy": "0.4.0", "consumer": "1.0"},
        latest={"exspy": "0.4.0"},
    )
    assert code == mod.EXIT_OK
    assert imported == ["exspy"]


def test_summary_skipped_without_path(monkeypatch, capsys):
    monkeypatch.setattr(mod, "installed_version", lambda name: None)
    code = mod.main(
        [
            "--manager",
            "conda",
            "--extensions",
            "exspy",
            "--extension-version",
            "release",
            "--hyperspy-version",
            "RnM",
            "--rosettasciio-version",
            "dev",
            "--no-imports",
        ]
    )
    assert code == mod.EXIT_CHECK_FAILED


def test_format_table_contains_rows():
    rows = [mod.Row("exspy", "strict", "0.3.2", "0.4.0", "stale")]
    table = mod.format_table(rows, "conda")
    assert "Package" in table
    assert "Latest (conda)" in table
    assert "exspy" in table


def test_usage_error_unknown_manager():
    with pytest.raises(SystemExit) as excinfo:
        mod.main(["--manager", "bogus"])
    assert excinfo.value.code == mod.EXIT_ERROR


def test_usage_error_unknown_version_mode():
    with pytest.raises(SystemExit) as excinfo:
        mod.main(["--manager", "conda", "--hyperspy-version", "dev"])
    assert excinfo.value.code == mod.EXIT_ERROR


def test_help_exit_zero():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "version" in proc.stdout.lower()
