"""Fixed playground check. No repository scripts are executed."""
WORKFLOW = ".github/workflows/sam-readme.yml"
CHECK = "Sam README"
YAML = """name: Sam playground
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
permissions:
  contents: read
jobs:
  readme:
    name: Sam README
    runs-on: ubuntu-latest
    timeout-minutes: 2
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
          fetch-depth: 0
      - name: Check README changes
        env:
          BASE: ${{ github.event.pull_request.base.sha }}
          HEAD: ${{ github.event.pull_request.head.sha }}
        run: |
          git diff --check "$BASE...$HEAD"
          test -s README.md
          grep -Eq '^## .+' README.md
          grep -qi 'Sam integration tests' README.md
          grep -qi 'signed' README.md
          grep -qi 'draft' README.md
"""


def setup(work):
    file = work / WORKFLOW
    file.parent.mkdir(parents=True, exist_ok=True)
    if file.exists() and file.read_text() != YAML:
        raise RuntimeError("Unexpected CI definition")
    file.write_text(YAML, newline="\n")
