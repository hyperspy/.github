"""Contract tests for integration_tests_report.yml (post-matrix smoke issue upsert)."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
REUSABLE = "integration_tests.yml"
REPORT = "integration_tests_report.yml"


def load_workflow(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def workflow_call_inputs() -> dict:
    data = load_workflow(WORKFLOWS / REPORT)
    triggers = data.get(True, data.get("on", {}))
    call = triggers.get("workflow_call", {})
    return call.get("inputs", {})


def report_job() -> dict:
    data = load_workflow(WORKFLOWS / REPORT)
    job = data["jobs"]["report"]
    assert isinstance(job, dict)
    return job


def report_steps() -> list[dict]:
    steps = report_job()["steps"]
    assert isinstance(steps, list)
    return steps


def upsert_step() -> dict:
    return next(
        s
        for s in report_steps()
        if s.get("name") == "Upsert the smoke-check failure issue"
    )


def test_workflow_call_inputs_and_defaults():
    inputs = workflow_call_inputs()
    assert inputs["artifact_pattern"]["default"] == "smoke-summary-*"
    assert inputs["issue_title"]["default"] == "⚠️ Version smoke check failed ⚠️"
    assert inputs["issue_label"]["default"] == "CI"
    assert inputs["assignees"]["default"] == "ericpre"


def test_report_job_permissions_are_issue_scoped():
    data = load_workflow(WORKFLOWS / REPORT)
    expected = {"contents": "read", "issues": "write"}
    assert data["permissions"] == expected
    assert data["jobs"]["report"]["permissions"] == expected


def test_gh_token_is_the_workflow_token():
    assert report_job()["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_download_step_reads_the_pattern_input():
    download = next(
        s for s in report_steps() if s.get("uses") == "actions/download-artifact@v8"
    )
    assert download["with"]["pattern"] == "${{ inputs.artifact_pattern }}"
    assert download["with"]["path"] == "version-smoke-summaries"


def test_upload_and_download_agree_on_the_summary_artifact():
    # the artifact name the legs upload (integration_tests.yml) is the key
    # the report workflow's download pattern matches
    steps = load_workflow(WORKFLOWS / REUSABLE)["jobs"]["integration_test"]["steps"]
    upload = next(
        s
        for s in steps
        if s.get("name") == "Upload smoke-summary artifact for the report job"
    )
    assert upload["with"]["name"] == "${{ steps.smoke_summary.outputs.name }}"
    set_name = next(s for s in steps if s.get("id") == "smoke_summary")
    assert "name=smoke-summary-" in set_name["run"]
    assert "version-smoke-summaries/*/version-smoke-summary.md" in upsert_step()["run"]


def test_upsert_comments_on_the_lowest_open_issue_else_creates():
    run = upsert_step()["run"]
    for token in (
        "gh issue list",
        "--state open",
        "--label",
        "select(.title == $title)",
        "| min",
        "gh issue comment",
        "gh issue create",
        "--title",
    ):
        assert token in run
    assert "${{ inputs.issue_title }}" in run
    assert "${{ inputs.issue_label }}" in run
    assert "${{ inputs.assignees }}" in run


def test_no_artifacts_means_no_issue():
    # a suite-only failure (or a leg failing before writing its summary)
    # must not file a smoke issue
    assert "exit 0" in upsert_step()["run"]
