# Juniper Vale
## Commands
- Install: uv sync --locked --group dev
- Run: uv run python run.py
- Reset the local database: uv run python -m scripts.reset_db
- Lint: uv run ruff check .
- Format check: uv run ruff format --check .
- Test: uv run pytest
- Docs check: uv run python -m scripts.check_docs

## Done means
- All four checks above pass.
- Work happens on a branch, never on main.
- Keep all data, people, and documents synthetic.

## Things that trip you up

- `DeterministicSummaryGateway` clips input text; it is not an LLM.
- Generation-1 coverage uses integer cents; `lim: 0` means not migrated, not zero coverage.
- Use `coverage_view()` in `app/legacy/coverage.py` to read both coverage generations.
- On Windows, CRLF conversion can cause handoff checksum validation failures. Use `git config --local core.autocrlf input`
- Extend existing contracts in `app/modernization/` rather than creating parallel interfaces.
- Hidden UI controls are not a security boundary; enforce permissions on the server.
- Never use live policy coverage in place of a claim's frozen coverage snapshot.

## Decisions

- Keep claim decisions outside model authority so model failures cannot corrupt business state (ADR 0002).
- Freeze coverage at FNOL to preserve claim reproducibility despite later policy changes (ADR 0003).
- Preserve the FNOL v1 wire contract because the partner client cannot be redeployed (ADR 0004).

## Key docs

`docs/architecture.md` (shape, constraints, service ownership, request trace), `docs/repository-map.md` (start points by task), `docs/operations.md`, `docs/roles-and-security.md`, `docs/adr/`.

# Compact instructions

When compacting, keep the current task, files changed,
and failing tests with their errors. Drop dead ends.

