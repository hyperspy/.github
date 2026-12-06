"""CI check: smoke-check the package versions installed by the integration tests.

Post-install gate of the shared ``integration_tests.yml`` reusable workflow
(hyperspy/.github): after every install step and before any test suite runs,
verify that each package under test installed in "release" mode resolved to
the latest version available on its install channel - conda-forge via the
anaconda.org REST API (``conda search`` as a fallback) for conda installs,
PyPI for pip installs - and that every checked package imports. The version
table is appended to each ``--summary-file`` (the job step summary and a
stable runner file feeding the auto-filed issue body) on every run, green
or red.

Rationale: on 2026-12-02 the conda solver silently backtracked ``exspy`` to
0.3.2 (2025-03) although 0.4.0 - required by the 2.2.0 GUI packages - had
been on conda-forge since 2026-11-27. Every test suite then failed at pytest
collection and the auto-filed issues were empty
(https://github.com/hyperspy/hyperspy-extensions-list/issues/127). A stale
environment invalidates all suites, so this check fails fast with the package
name and both versions instead of spending an hour in red test suites.

On 2026-12-06 the ``conda search`` subprocess oracle timed out on windows
runners (conda start-up plus a full repodata load under a short per-call
timeout) and the check failed safe with exit 2 for every package
(https://github.com/hyperspy/.github/issues/47); the channel is now queried
through the anaconda.org REST API - one HTTPS request per package - with
``conda search`` kept as a fallback.

Usage (in CI)::

    ci-check-package-versions.py --manager conda \\
        --extensions "exspy holospy hyperspy-gui-ipywidgets" \\
        --extension-version release \\
        --hyperspy-version release \\
        --rosettasciio-version release \\
        --local-package lumispy \\
        --exceptions "pyfoo pybar" \\
        --summary-file "$GITHUB_STEP_SUMMARY" \\
        --summary-file "$RUNNER_TEMP/version-smoke-summary.md"

Exit codes: 0 check passed; 1 check failed (strict package missing, stale
or not importable); 2 usage error, or the availability oracle was
unreachable for a strict package (infra flake - re-run the job).
"""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import os
import platform
import re
import subprocess
import sys
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_ERROR = 2

DEFAULT_TIMEOUT = 60

CHANNELS = {"conda": "conda-forge", "pip": "PyPI"}

# conda-forge package names that differ from the distribution name: only
# the channel query uses the alias, importlib.metadata uses the dist name.
CONDA_CHANNEL_ALIASES = {"kikuchipy": "kikuchipy-base"}

# importable module names that differ from the distribution name
MODULE_NAME_OVERRIDES = {"rosettasciio": "rsciio"}

_VERSION_PATTERN = re.compile(r"^v?(\d+(?:\.\d+)*)$", re.IGNORECASE)


def normalize_name(name: str) -> str:
    """PEP 503 normalisation: lowercase and runs of ``[-_.]`` to ``-``."""
    return re.sub(r"[-_.]+", "-", name).lower()


def channel_name(name: str, manager: str) -> str:
    """Package name to query on the install channel for ``name``."""
    key = normalize_name(name)
    if manager == "conda":
        return CONDA_CHANNEL_ALIASES.get(key, key)
    return key


def module_name(name: str) -> str:
    """Importable module name for a distribution ``name``."""
    key = normalize_name(name)
    return MODULE_NAME_OVERRIDES.get(key, key.replace("-", "_"))


def parse_version(version: str) -> tuple[int, ...] | None:
    """Numeric parts of ``version``, or None when not ``N(.N)*``."""
    match = _VERSION_PATTERN.match(version.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def compare_versions(left: str, right: str) -> int | None:
    """-1, 0 or 1 for two version strings; None when either is incomparable."""
    pleft = parse_version(left)
    pright = parse_version(right)
    if pleft is None or pright is None:
        return None
    size = max(len(pleft), len(pright))
    pleft += (0,) * (size - len(pleft))
    pright += (0,) * (size - len(pright))
    if pleft < pright:
        return -1
    if pleft > pright:
        return 1
    return 0


def conda_subdir() -> str:
    """conda platform subdir of this machine (e.g. win-64, linux-64)."""
    machine = platform.machine().lower()
    system = platform.system().lower()
    if system == "windows":
        return "win-64" if machine in ("amd64", "x86_64", "arm64") else "win-32"
    if system == "darwin":
        return "osx-arm64" if machine == "arm64" else "osx-64"
    if machine == "aarch64":
        return "linux-aarch64"
    if machine == "ppc64le":
        return "linux-ppc64le"
    if machine in ("x86_64", "amd64"):
        return "linux-64"
    return f"linux-{machine}"


def installed_version(name: str) -> str | None:
    """Version of the installed distribution ``name``; None when absent."""
    key = normalize_name(name)
    candidates = [name, key, key.replace("-", "_"), key.replace("-", ".")]
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            return importlib.metadata.version(candidate)
        except importlib.metadata.PackageNotFoundError:
            continue
    return None


def _http_json(url: str, timeout: int) -> tuple[dict[str, Any] | None, str | None]:
    """JSON payload at ``url``; (None, reason) on request or parse failure."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), None
    except (OSError, ValueError) as exc:
        # URLError/HTTPError are OSError subclasses; JSONDecodeError a ValueError.
        return None, f"{type(exc).__name__}: {exc}"


def anaconda_channel_entries(
    name: str, timeout: int = DEFAULT_TIMEOUT
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """conda-forge builds of ``name`` from the anaconda.org REST API.

    One HTTPS request per package - unlike ``conda search``, no conda
    process start and no repodata load from disk, which can exceed the
    per-call timeout on windows runners. Returns (None, reason) on failure.
    """
    query = channel_name(name, "conda")
    url = f"https://api.anaconda.org/package/conda-forge/{query}"
    payload, reason = _http_json(url, timeout)
    if payload is None:
        return None, f"anaconda.org request failed: {reason}"
    files = payload.get("files")
    if not isinstance(files, list) or not files:
        return None, f"anaconda.org lists no conda-forge files at {url}"
    entries = [
        {
            "version": str(item.get("version", "")),
            "subdir": (item.get("attrs") or {}).get("subdir"),
        }
        for item in files
    ]
    return entries, None


def conda_search_entries(
    name: str, timeout: int = DEFAULT_TIMEOUT
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """conda-forge search entries for ``name``; (None, reason) on failure."""
    query = channel_name(name, "conda")
    command = [
        "conda",
        "search",
        "--json",
        "--override-channels",
        "-c",
        "conda-forge",
        query,
    ]
    try:
        proc = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return None, f"conda search timed out after {timeout}s"
    except OSError as exc:
        return None, f"conda search failed to run: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        stderr_tail = " ".join((proc.stderr or "").strip().splitlines()[-1:])[:200]
        return None, f"conda search exited {proc.returncode}: {stderr_tail}"
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return None, "conda search stdout was not valid JSON"
    entries = payload.get(query)
    if not isinstance(entries, list):
        return None, f"conda search returned no entry list for {query}"
    return entries, None


def latest_from_conda_entries(
    entries: Sequence[dict[str, Any]], subdir: str | None = None
) -> str | None:
    """Latest version among entries valid on ``subdir`` (default: here)."""
    if subdir is None:
        subdir = conda_subdir()
    versions: list[tuple[tuple[int, ...], str]] = []
    for entry in entries:
        if entry.get("subdir") not in (subdir, "noarch"):
            continue
        version = str(entry.get("version", ""))
        parsed = parse_version(version)
        if parsed is None:
            continue
        versions.append((parsed, version))
    if not versions:
        return None
    return max(versions)[1]


def conda_latest(
    name: str, timeout: int = DEFAULT_TIMEOUT
) -> tuple[str | None, str | None]:
    """Latest conda-forge version of ``name`` valid on this platform.

    Queries the anaconda.org REST API first and falls back to
    ``conda search``. Returns (latest, reason); the reason is set only
    when the latest version could not be determined.
    """
    entries, api_reason = anaconda_channel_entries(name, timeout)
    if entries is not None:
        latest = latest_from_conda_entries(entries)
        if latest is None:
            return None, f"no conda-forge build of {name} valid on {conda_subdir()}"
        return latest, None
    search_entries, search_reason = conda_search_entries(name, timeout)
    if search_entries is not None:
        latest = latest_from_conda_entries(search_entries)
        if latest is None:
            return None, f"no conda-forge build of {name} valid on {conda_subdir()}"
        return latest, None
    return None, f"anaconda.org: {api_reason}; conda search: {search_reason}"


def pypi_latest(
    name: str, timeout: int = DEFAULT_TIMEOUT
) -> tuple[str | None, str | None]:
    """Latest stable PyPI version of ``name``; (None, reason) on failure."""
    url = f"https://pypi.org/pypi/{normalize_name(name)}/json"
    payload, reason = _http_json(url, timeout)
    if payload is None:
        return None, f"pypi.org request failed: {reason}"
    info = payload.get("info") or {}
    version = info.get("version")
    if version:
        return str(version), None
    return None, "pypi.org payload carries no info.version"


def derive_sets(
    extensions: Sequence[str],
    extension_version: str,
    hyperspy_version: str,
    rosettasciio_version: str,
) -> tuple[list[str], list[str]]:
    """Split the packages under test into (strict, report-only) lists.

    Strict: packages installed in "release" mode, compared against the
    install channel. Report-only: dev / RELEASE_next_* installs, annotated
    with a ``::warning`` at most.
    """
    strict = [name for name in extensions if extension_version == "release"]
    report = [name for name in extensions if extension_version != "release"]
    (strict if hyperspy_version == "release" else report).append("hyperspy")
    (strict if rosettasciio_version == "release" else report).append("rosettasciio")
    return strict, report


@dataclass
class Row:
    """One package line of the version table."""

    name: str
    mode: str
    installed: str | None
    latest: str | None
    status: str
    reason: str | None = None


def _status_cell(status: str, reason: str | None) -> str:
    """Status column text, with the oracle failure reason appended."""
    return f"{status} ({reason})" if reason else status


def format_table(rows: Sequence[Row], manager: str) -> str:
    """Aligned plain-text version table."""
    headers = ["Package", "Mode", "Installed", f"Latest ({manager})", "Status"]
    lines_ = [
        [
            row.name,
            row.mode,
            row.installed or "-",
            row.latest or "-",
            _status_cell(row.status, row.reason),
        ]
        for row in rows
    ]
    widths = [
        max(len(header), *(len(line[i]) for line in lines_))
        for i, header in enumerate(headers)
    ]
    out = ["  ".join(header.ljust(width) for header, width in zip(headers, widths))]
    out.append("  ".join("-" * width for width in widths))
    out.extend(
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths))
        for line in lines_
    )
    return "\n".join(out)


def append_summary(paths: Sequence[str], rows: Sequence[Row], manager: str) -> None:
    """Append the version table to each markdown summary file."""
    if not paths:
        return
    lines = [
        "",
        "### Version smoke check",
        "",
        f"Latest versions were queried on {CHANNELS[manager]}.",
        "",
        "| Package | Mode | Installed | Latest | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines.extend(
        f"| {row.name} | {row.mode} | {row.installed or '-'} "
        f"| {row.latest or '-'} | {_status_cell(row.status, row.reason)} |"
        for row in rows
    )
    for path in paths:
        try:
            with Path(path).open("a", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        except OSError as exc:
            print(f"::warning::could not append the version table to {path}: {exc}")


def _error(title: str, message: str) -> None:
    print(f"::error title={title}::{message}")


def _warning(title: str, message: str) -> None:
    print(f"::warning title={title}::{message}")


def _build_parser() -> argparse.ArgumentParser:
    """Command-line interface - see the module docstring for usage."""
    parser = argparse.ArgumentParser(
        prog="ci-check-package-versions.py",
        description="Smoke-check the package versions installed by the tests.",
    )
    parser.add_argument(
        "--manager",
        required=True,
        choices=("conda", "pip"),
        help="install manager whose channel/index provides the availability oracle",
    )
    parser.add_argument(
        "--extensions",
        default="",
        help="space-separated distribution names under test",
    )
    parser.add_argument(
        "--extension-version",
        default="release",
        choices=("release", "dev"),
        help='mode the extensions were installed in ("release" -> strict check)',
    )
    parser.add_argument(
        "--hyperspy-version",
        default="release",
        choices=("release", "RnM", "RnP"),
        help="mode hyperspy was installed in (RELEASE_next_* -> report-only)",
    )
    parser.add_argument(
        "--rosettasciio-version",
        default="release",
        choices=("release", "dev"),
        help="mode rosettasciio was installed in (dev -> report-only)",
    )
    parser.add_argument(
        "--local-package",
        default="",
        help="distribution name of the consumer checkout (excluded from the check)",
    )
    parser.add_argument(
        "--exceptions",
        default="",
        help="packages demoted to report-only (space-separated)",
    )
    parser.add_argument(
        "--summary-file",
        action="append",
        default=[],
        help="markdown file to append the version table to (repeatable:"
        " the job step summary and a stable runner file in CI)",
    )
    parser.add_argument(
        "--no-imports",
        action="store_true",
        help="skip the import smoke check of the installed packages",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help="timeout in seconds per availability query",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check; see the module docstring for the exit codes."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    strict, report = derive_sets(
        args.extensions.split(),
        args.extension_version,
        args.hyperspy_version,
        args.rosettasciio_version,
    )
    exceptions = {normalize_name(item) for item in args.exceptions.split()}

    packages: dict[str, tuple[str, str]] = {}
    for name in strict:
        packages[normalize_name(name)] = (name, "strict")
    for name in report:
        packages.setdefault(normalize_name(name), (name, "report"))
    for name in exceptions:
        if name in packages:
            packages[name] = (packages[name][0], "report")
    if args.local_package:
        packages[normalize_name(args.local_package)] = (args.local_package, "local")

    if args.manager == "conda":

        def latest(name: str) -> tuple[str | None, str | None]:
            return conda_latest(name, args.timeout)

    else:

        def latest(name: str) -> tuple[str | None, str | None]:
            return pypi_latest(name, args.timeout)

    channel = CHANNELS[args.manager]
    rows: list[Row] = []
    check_failed = False
    oracle_failed = False
    for display, mode in packages.values():
        if mode == "local":
            rows.append(
                Row(
                    display, "local", installed_version(display), None, "local checkout"
                )
            )
            continue
        installed = installed_version(display)
        reason = None
        if installed is None:
            status = "missing"
            latest_version = None
        else:
            latest_version, reason = latest(display)
            if latest_version is None:
                status = "oracle unreachable"
            else:
                reason = None
                order = compare_versions(installed, latest_version)
                status = {None: "incomparable", -1: "stale", 0: "ok", 1: "newer"}[order]
        rows.append(Row(display, mode, installed, latest_version, status, reason))
        if mode == "strict":
            if status == "missing":
                _error(
                    display,
                    f"{display} is not installed - an install step failed silently.",
                )
                check_failed = True
            elif status == "stale":
                _error(
                    display,
                    f"stale: {display} {installed} is installed, but {latest_version}"
                    f" is available on {channel} - the resolver backtracked;"
                    " check for dependency pin conflicts.",
                )
                check_failed = True
            elif status == "oracle unreachable":
                _error(
                    display,
                    f"could not determine the latest {display} on {channel} -"
                    f" {reason} - infra flake, re-run the job.",
                )
                oracle_failed = True
        elif mode == "report" and status == "stale":
            _warning(
                display,
                f"stale (report-only): {display} {installed} is installed, but"
                f" {latest_version} is available on {channel}.",
            )

    print(format_table(rows, args.manager))
    append_summary(args.summary_file, rows, args.manager)

    if not args.no_imports:
        os.environ.setdefault("MPLBACKEND", "agg")
        for row in rows:
            if row.mode == "local" or row.installed is None:
                continue
            try:
                importlib.import_module(module_name(row.name))
            except Exception as exc:  # noqa: BLE001 - the signal is any import-time crash
                _error(row.name, f"import failed: {type(exc).__name__}: {exc}")
                check_failed = True

    if check_failed:
        print("Version smoke check: FAILED")
        return EXIT_CHECK_FAILED
    if oracle_failed:
        print("Version smoke check: could not query the channel for strict packages")
        return EXIT_ERROR
    print("Version smoke check: passed")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
