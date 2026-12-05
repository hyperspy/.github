"""Contract tests for integration_tests.yml and its local callers."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
REUSABLE = "integration_tests.yml"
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


def local_callers() -> dict[str, dict]:
    callers = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name == REUSABLE:
            continue
        data = load_workflow(path)
        for job in (data.get("jobs") or {}).values():
            if (
                isinstance(job, dict)
                and job.get("uses") == f"./.github/workflows/{REUSABLE}"
            ):
                callers[path.name] = job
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


def test_smoke_failure_issue_step_condition():
    steps = integration_steps()
    report = next(
        s
        for s in steps
        if s.get("name") == "Report smoke-check failure as GitHub Issue"
    )
    for clause in (
        "failure()",
        "inputs.REPORT_FAILURE_AS_ISSUE",
        "github.repository == 'hyperspy/hyperspy-extensions-list'",
        "steps.smoke_check.outcome == 'failure'",
    ):
        assert clause in report["if"]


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
    assert SELFTEST in callers
    for name, job in callers.items():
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
    with_ = local_callers()[SELFTEST]["with"]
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
    assert with_["REPORT_FAILURE_AS_ISSUE"] is False
