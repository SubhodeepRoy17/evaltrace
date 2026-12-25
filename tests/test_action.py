from pathlib import Path

import yaml

from evaltrace import __version__


def test_composite_action_metadata() -> None:
    path = Path(__file__).resolve().parents[1] / "action.yml"
    action = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert action["runs"]["using"] == "composite"
    assert {key: spec["default"] for key, spec in action["inputs"].items()} == {
        "baseline_dir": "cassettes/baseline",
        "candidate_dir": "cassettes/candidate",
        "policy_path": "evaltrace.yaml",
        "evaltrace_version": __version__,
        "comment_on_pr": "true",
        "fail_on_regression": "true",
    }
    steps = action["runs"]["steps"]
    assert any(step.get("id") == "compare" for step in steps)
    assert all("uses" in step or ("run" in step and "shell" in step) for step in steps)
    for name in ("report", "status"):
        assert (
            action["outputs"][name]["value"]
            == "${{ steps.compare.outputs." + name + " }}"
        )
