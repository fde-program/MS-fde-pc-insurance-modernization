#!/bin/bash
# Keeps Claude working until lint, tests and docs checks pass.
INPUT=$(cat)
# Already sent back once: let it stop, so it can't loop and burn usage.
[ "$(echo "$INPUT" | jq -r '.stop_hook_active')" = "true" ] && exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
# Nothing changed since the last commit: nothing to check.
if git diff --quiet HEAD -- && [ -z "$(git ls-files --others --exclude-standard)" ]; then
  exit 0
fi
OUT=$( (uv run ruff check . && uv run ruff format --check . \
  && uv run pytest && uv run python -m scripts.check_docs) 2>&1 )
if [ $? -ne 0 ]; then
  echo "Checks failed. Fix them before you finish:" >&2
  echo "$OUT" | tail -n 40 >&2
  exit 2
fi
exit 0