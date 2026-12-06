"""Contract tests for integration_tests.yml and its local callers."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
REUSABLE = "integration_tests.yml"
REPORT = "integration_tests_report.yml"
SELFTEST = "integration_tests_selftest.yml"


def load_workflow(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def workflow_call_inputs() -> dict:
    data = load_workflow(WORKFLOWS / REUSABLE)
    triggers = data.get(True, data.get("on", {}))
    call = triggers.get("workflow_call", {})
    return call.get("inputs", {})


def integration_steps() -> list[dict]:
    data = load_workflow(WORKFLOWS / REUSABLE)
    steps = data["jobs"]["integration_test"]["steps"]
    assert isinstance(steps, list)
    return steps


def local_callers() -> dict[str, list[dict]]:
    callers: dict[str, list[dict]] = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name == REUSABLE:
            continue
        data = load_workflow(path)
        for job in (data.get("jobs") or {}).values():
            if (
                isinstance(job, dict)
                and job.get("uses") == f"./.github/workflows/{REUSABLE}"
            ):
                callers.setdefault(path.name, []).append(job)
    return callers


def test_version_check_inputs_declared():
    inputs = workflow_call_inputs()
    assert inputs["VERSION_CHECK"]["default"] is True
    assert inputs["VERSION_CHECK_EXCEPTIONS"]["default"] == ""


def test_suites_skip_after_smoke_check_failure():
    suites = [s for s in integration_steps() if "Test Suite" in (s.get("name") or "")]
    assert len(suites) == 11
    for step in suites:
        assert "steps.smoke_check.outcome != 'failure'" in step.get("if", "")


def test_smoke_summary_upload_steps_condition():
    steps = integration_steps()
    set_name = next(s for s in steps if s.get("id") == "smoke_summary")
    upload = next(
        s
        for s in steps
        if s.get("name") == "Upload smoke-summary artifact for the report job"
    )
    for step in (set_name, upload):
        for clause in (
            "failure()",
            "inputs.REPORT_FAILURE_AS_ISSUE",
            "steps.smoke_check.outcome == 'failure'",
        ):
            assert clause in step["if"]
    assert upload["uses"] == "actions/upload-artifact@v7"
    assert upload["with"]["name"] == "${{ steps.smoke_summary.outputs.name }}"
    assert upload["with"]["path"] == "${{ runner.temp }}/version-smoke-summary.md"


def test_rsciio_cache_restore_skipped_without_label():
    restores = [
        s
        for s in integration_steps()
        if s.get("uses") == "ssciwr/pooch-cache@v1"
        and str((s.get("with") or {}).get("name", "")).startswith("rsciio-")
    ]
    assert len(restores) == 1
    assert "inputs.RSCIIO_CACHE_POOCH_LABEL != ''" in restores[0]["if"]


def test_pooch_install_is_unconditional_and_caching_stays_gated():
    steps = integration_steps()
    install = next(s for s in steps if s.get("name") == "Install pooch")
    # the always-run RosettaSciIO suite imports pooch at collection time
    # (rsciio.tests.registry), so pooch must be installed for every caller
    assert "if" not in install
    for name in ("Get pooch cache paths", "Cache pooch data"):
        step = next(s for s in steps if s.get("name") == name)
        assert "inputs.CACHE_POOCH != ''" in step.get("if", "")


def test_local_callers_pass_known_inputs():
    inputs = workflow_call_inputs()
    callers = local_callers()
    assert callers[SELFTEST], "the self-test must call the reusable workflow"
    for name, jobs in callers.items():
        for job in jobs:
            for key, value in (job.get("with") or {}).items():
                assert key in inputs, f"{name}: unknown input {key}"
                if inputs[key].get("type") == "boolean":
                    assert isinstance(value, bool), f"{name}: {key} must be a boolean"


def test_selftest_caches_rsciio_test_data():
    caller = load_workflow(WORKFLOWS / SELFTEST)
    download = caller["jobs"]["download_rsciio_test_data"]
    assert download["uses"] == "./.github/workflows/download_rsciio_test_data.yml"
    assert download["with"]["VERSION"] == "release"
    job = caller["jobs"]["integration_tests_selftest"]
    assert "download_rsciio_test_data" in job["needs"]
    assert (
        job["with"]["RSCIIO_CACHE_POOCH_LABEL"]
        == "${{ needs.download_rsciio_test_data.outputs.VERSION }}"
    )


def test_selftest_caller_uses_the_fast_path():
    jobs = local_callers()[SELFTEST]
    job = next(job for job in jobs if str(job.get("name", "")).startswith("Fast-path"))
    with_ = job["with"]
    assert with_["EXTENSIONS"] == ""
    assert with_["EXTENSION_VERSION"] == "dev"
    assert with_["HYPERSPY_VERSION"] == "release"
    assert with_["ROSETTASCIIO_VERSION"] == "release"
    assert with_["INSTALL_SOURCE_FROM_REPOSITORY"] is False
    assert with_["USE_CONDA"] is False
    assert with_["RSCIIO_CACHE_POOCH_LABEL"] == (
        "${{ needs.download_rsciio_test_data.outputs.VERSION }}"
    )
    assert with_["PYTEST_ARGS"] == "--collect-only"
    assert with_["VERSION_CHECK"] is True
    assert with_["REPORT_FAILURE_AS_ISSUE"] is True


def test_issue_body_reads_the_stable_summary_file():
    steps = integration_steps()
    smoke = next(s for s in steps if s.get("id") == "smoke_check")
    # $GITHUB_STEP_SUMMARY is a per-step file: the smoke step also writes
    # its table to a stable runner file, which is the copy uploaded as an
    # artifact for the report job (hyperspy/.github#47 - the first auto-issue
    # was empty)
    assert smoke["run"].count("--summary-file") >= 2
    assert '"$GITHUB_STEP_SUMMARY"' in smoke["run"]
    assert '"$RUNNER_TEMP/version-smoke-summary.md"' in smoke["run"]
    upload = next(
        s
        for s in steps
        if s.get("name") == "Upload smoke-summary artifact for the report job"
    )
    assert upload["with"]["path"] == "${{ runner.temp }}/version-smoke-summary.md"


def test_no_issue_creation_from_the_integration_job():
    # The smoke issue is filed by a separate report job of the caller
    # (integration_tests_report.yml) once the matrix finished: one report
    # per run instead of one per failing leg, and the integration job no
    # longer needs an issues-write token for it. The suite-failure report
    # steps below still use the caller's issues: write.
    for step in integration_steps():
        assert "gh issue" not in step.get("run", ""), step.get("name")


def test_selftest_has_a_windows_conda_leg():
    caller = load_workflow(WORKFLOWS / SELFTEST)
    job = caller["jobs"]["integration_tests_selftest_conda"]
    assert job["with"]["USE_CONDA"] is True
    assert job["with"]["PLATFORM"] == "windows-latest"
    assert job["with"]["EXTENSIONS"] == ""
    assert job["with"]["EXTENSION_VERSION"] == "dev"
    assert job["with"]["HYPERSPY_VERSION"] == "release"
    assert job["with"]["ROSETTASCIIO_VERSION"] == "release"
    assert "download_rsciio_test_data" in job["needs"]
    assert (
        job["with"]["RSCIIO_CACHE_POOCH_LABEL"]
        == "${{ needs.download_rsciio_test_data.outputs.VERSION }}"
    )
    assert job["with"]["VERSION_CHECK"] is True
    assert job["with"]["REPORT_FAILURE_AS_ISSUE"] is True


def test_selftest_triggers_on_report_workflow_changes():
    caller = load_workflow(WORKFLOWS / SELFTEST)
    triggers = caller.get(True, caller.get("on", {}))
    for event in ("push", "pull_request"):
        assert ".github/workflows/" + REPORT in triggers[event]["paths"]


def test_selftest_reports_smoke_failures():
    caller = load_workflow(WORKFLOWS / SELFTEST)
    job = caller["jobs"]["integration_tests_report_selftest"]
    assert job["uses"] == f"./.github/workflows/{REPORT}"
    assert set(job["needs"]) == {
        "integration_tests_selftest",
        "integration_tests_selftest_conda",
    }
    assert "always()" in job["if"]
    assert "result == 'failure'" in job["if"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}
