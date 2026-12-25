"""Scaffold an EvalTrace project without replacing user files."""

from pathlib import Path

import yaml

from . import __version__
from .policy import Policy

_WORKFLOW = """name: EvalTrace
on: [pull_request]

permissions:
  contents: read

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          path: candidate
          persist-credentials: false
      - uses: actions/checkout@v6
        with:
          ref: ${{ github.event.pull_request.base.sha }}
          path: baseline
          persist-credentials: false
      - uses: actions/setup-python@v6
        with:
          python-version: '3.13'
      - run: python -m pip install evaltrace==__VERSION__
      - name: Validate recordings and compare with the base branch
        working-directory: candidate
        shell: bash
        run: |
          shopt -s nullglob
          for file in cassettes/*.json; do
            evaltrace doctor "$file"
            if [[ -f "../baseline/$file" ]]; then
              evaltrace diff "../baseline/$file" "$file" --policy evaltrace.yaml
            fi
          done
          for file in ../baseline/cassettes/*.json; do
            if [[ ! -f "${file#../baseline/}" ]]; then
              echo "Missing cassette: ${file#../baseline/}"
              exit 1
            fi
          done
"""


def initialize(root: Path, *, project: bool) -> list[str]:
    """Create missing project files. Plain init requires a new policy."""
    files = {"evaltrace.yaml": yaml.safe_dump(Policy().model_dump(), sort_keys=False)}
    if project:
        files["cassettes/.gitkeep"] = ""
        files[".github/workflows/evaltrace.yml"] = _WORKFLOW.replace(
            "__VERSION__", __version__
        )

    created = []
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(content)
        except FileExistsError:
            if not project or not path.is_file():
                raise
        else:
            created.append(name)
    return created
