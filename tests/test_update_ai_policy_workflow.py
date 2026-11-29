import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPLIANCE = REPO_ROOT / ".github" / "workflows" / "compliance.yml"
UPDATE = REPO_ROOT / ".github" / "workflows" / "update-ai-policy.yml"
SCHEDULE = REPO_ROOT / ".github" / "workflows" / "update-ai-policy-schedule.yml"
POLICY_SCRIPT = REPO_ROOT / "scripts" / "check-agents-policy.py"


@pytest.fixture
def refresh_step(tmp_path):
    """Run the actual workflow refresh command against a temporary checkout."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("The policy-update workflow uses bash")

    tooling = tmp_path / ".hyperspy-github"
    (tooling / "scripts").mkdir(parents=True)
    shutil.copyfile(POLICY_SCRIPT, tooling / "scripts" / POLICY_SCRIPT.name)
    shutil.copyfile(REPO_ROOT / "AI-POLICY.md", tooling / "AI-POLICY.md")

    workflow = UPDATE.read_text(encoding="utf-8")
    step = workflow.split("      - name: Refresh the pinned policy block\n", 1)[1]
    step = step.split("\n      - name:", 1)[0]
    command = textwrap.dedent(step.split("        run: |\n", 1)[1])
    # Use this test environment's Python; the runner uses python from PATH.
    command = command.replace("python ", f"{shlex.quote(sys.executable)} ")
    env = {**os.environ, "AGENTS_FILE": "AGENTS.md"}

    def run():
        return subprocess.run(
            [bash, "-e", "-o", "pipefail", "-c", command],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    return run


@pytest.mark.parametrize("stale_block", [False, True])
def test_refresh_step_updates_then_accepts_current_policy(
    tmp_path, refresh_step, stale_block
):
    target = tmp_path / "AGENTS.md"
    initial = "# Existing instructions\n"
    if stale_block:
        initial += (
            "<!-- hyperspy-ai-policy:begin -->\n"
            "Outdated policy\n"
            "<!-- hyperspy-ai-policy:end -->\n"
        )
    target.write_text(initial, encoding="utf-8")

    updated = refresh_step()
    assert updated.returncode == 0, updated.stderr
    result = target.read_text(encoding="utf-8")
    assert result.startswith("# Existing instructions\n")
    assert "<!-- hyperspy-ai-policy:begin -->" in result
    assert "Outdated policy" not in result

    unchanged = refresh_step()
    assert unchanged.returncode == 0, unchanged.stderr
    assert target.read_text(encoding="utf-8") == result


@pytest.mark.parametrize("initial", [None, "<!-- hyperspy-ai-policy:begin -->\n"])
def test_refresh_step_rejects_missing_or_malformed_target(
    tmp_path, refresh_step, initial
):
    target = tmp_path / "AGENTS.md"
    if initial is not None:
        target.write_text(initial, encoding="utf-8")

    result = refresh_step()
    assert result.returncode == 2
    assert "ERROR:" in result.stderr
    if initial is None:
        assert not target.exists()
    else:
        assert target.read_text(encoding="utf-8") == initial


def test_refresh_step_rejects_an_unsuccessful_fix(tmp_path, refresh_step):
    target = tmp_path / "AGENTS.md"
    target.write_text("# Existing instructions\n", encoding="utf-8")
    script = tmp_path / ".hyperspy-github" / "scripts" / POLICY_SCRIPT.name
    script.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")

    result = refresh_step()
    assert result.returncode == 1
    assert target.read_text(encoding="utf-8") == "# Existing instructions\n"


@pytest.mark.parametrize("workflow", [COMPLIANCE, UPDATE])
def test_policy_workflows_default_to_main(workflow: Path) -> None:
    text = workflow.read_text(encoding="utf-8")
    match = re.search(r"(?m)^      tooling_ref:\n((?: {8}[^\n]*\n)+)", text)
    assert match is not None
    assert re.search(r"(?m)^        default: main$", match.group(1))


def test_compliance_workflow_is_read_only() -> None:
    text = COMPLIANCE.read_text(encoding="utf-8")

    assert "workflow_call:" in text
    assert "permissions:\n  contents: read\n" in text
    assert not re.search(r"(?m)^\s+[\w-]+:\s*write(?:\s|$)", text)
    assert "update_policy" not in text
    assert "peter-evans/create-pull-request" not in text
    assert "if: ${{ inputs.check_changelog }}" in text
    assert "if: ${{ inputs.check_agents_policy }}" in text


def test_policy_update_workflow_uses_a_separate_write_job() -> None:
    text = UPDATE.read_text(encoding="utf-8")

    assert "workflow_call:" in text
    assert "contents: write" in text
    assert "pull-requests: write" in text
    assert "peter-evans/create-pull-request@v8" in text
    assert "add-paths: ${{ inputs.agents_file }}" in text
    assert "branch: ${{ inputs.policy_branch }}" in text
    assert "draft: false" in text


def test_policy_update_schedule_calls_updater() -> None:
    text = SCHEDULE.read_text(encoding="utf-8")

    assert 'cron: "17 3 * * *"' in text
    assert "uses: hyperspy/.github/.github/workflows/update-ai-policy.yml@main" in text
    assert "contents: write" in text
    assert "pull-requests: write" in text
    assert "tooling_ref: main" in text
