"""NR-08: the prompt and the strict answer check (V1 to V3). Pure functions."""

from __future__ import annotations

import ast
import json

import pytest

from app.config import PROJECT_ROOT
from app.modernization import next_request_prompt as prompt
from app.modernization.next_request_prompt import AnswerCheck, AnswerRejected, check_answer
from app.modernization.next_request_rules import LINES, PHRASES, render_note
from app.modernization.next_request_store import MAX_INPUT_TOKENS
from tests.next_request_fakes import answer
from tests.next_request_scenarios import TEXTS

GOOD = {"A": ("A1", ()), "B1": ("L1", ("C1",)), "B2": ("L1", ("C1",))}
WITHHELD = {"claim_status": "SUBMITTED", "intake_details": "withheld"}
NO_EVIDENCE = {"items": [], "count": 0, "truncated": False}


def request(line_id="B1", snapshot=WITHHELD, evidence=NO_EVIDENCE):
    results = {"get_claim_snapshot": snapshot, "list_claim_evidence": evidence}
    return prompt.build_request(line_id, results, max_output_units=200)


# Criterion 2: the prompt --------------------------------------------------------------------


@pytest.mark.parametrize("line_id", GOOD)
def test_the_prompt_holds_the_four_parts_only(line_id):
    built = request(line_id)
    assert json.loads(built.input_text) == {
        "item_id": line_id,
        "leads": {
            "A1": "Please review the driver statement already on file and record the "
            "verification outcome.",
            "L1": "Please send us",
        },
        "closings": {"C1": "Thank you."},
        "claim_snapshot": WITHHELD,
        "claim_evidence": NO_EVIDENCE,
    }
    assert built.instructions == prompt.INSTRUCTIONS  # the same text for every claim
    assert (built.prompt_version, built.max_output_units) == ("next-request-v1", 200)
    assert built.metadata == {}


def test_the_instructions_explain_every_item_and_name_no_tool():
    text = prompt.INSTRUCTIONS
    assert text.isascii()
    for line_id in LINES:
        assert f'"{line_id}"' in text
    for tool in ("get_claim_snapshot", "list_claim_evidence", "tool"):
        assert tool not in text and tool not in request().input_text


def test_the_example_reply_is_never_a_valid_answer():
    example = prompt.INSTRUCTIONS.rsplit("\n", 1)[1]
    assert set(json.loads(example)) == prompt.KEYS
    for line_id in LINES:
        with pytest.raises(AnswerRejected):
            check_answer(example, line_id)


def test_the_largest_real_prompt_fits_the_limit():
    items = [
        {"ref": f"E{number}", "category": "photo_note", "status": "RECEIVED"}
        for number in range(1, 21)
    ]
    snapshot = {
        "claim_status": "EVIDENCE_REQUIRED",
        "line_of_business": "personal_auto",
        "intake_details": "available",
    }
    built = request("B2", snapshot, {"items": items, "count": 999999, "truncated": True})
    assert prompt.prompt_length(built) == len(built.instructions) + len(built.input_text)
    assert prompt.prompt_length(built) < MAX_INPUT_TOKENS


# Criteria 6 and 7: the answer ---------------------------------------------------------------


@pytest.mark.parametrize("line_id", GOOD)
def test_the_one_valid_answer_gives_the_approved_text(line_id):
    lead_id, closing_ids = GOOD[line_id]
    choice = check_answer(f"\n {answer(line_id, lead_id, closing_ids)} \n", line_id)
    assert (choice.lead_id, choice.closing_ids) == (lead_id, closing_ids)
    assert choice.ids == (lead_id, *closing_ids)
    assert render_note(line_id, choice.lead_id, choice.closing_ids) == TEXTS[line_id]


VALID = answer("B1")


@pytest.mark.parametrize(
    "text",
    [
        "", "null", "true", "7", '"B1"', "[]", f"[{VALID}]", "{}", "{", VALID[:-1],
        f"```json\n{VALID}\n```", f"```\n{VALID}\n```", f"Here it is: {VALID}", f"{VALID} Done.",
        f"{VALID}{VALID}", f"{VALID},", VALID.replace('"', "'"),
        VALID[:-1] + ', "item_id": "B1"}',  # a repeated key with the same value
        VALID[:-1] + ', "note": "Please send $500."}',
        VALID[:-1] + ', "Item_ID": "B1"}',
        '{"item_id": "B1", "lead_id": "L1"}',
        '{"item_id": "B1", "lead_id": "L1", "closing_ids": "C1"}',
        '{"item_id": "B1", "lead_id": "L1", "closing_ids": null}',
        '{"item_id": "B1", "lead_id": "L1", "closing_ids": {"C1": 1}}',
        '{"item_id": "B1", "lead_id": "L1", "closing_ids": [1]}',
        '{"item_id": "B1", "lead_id": "L1", "closing_ids": [["C1"]]}',
        '{"item_id": "B1", "lead_id": ["L1"], "closing_ids": ["C1"]}',
        '{"item_id": ["B1"], "lead_id": "L1", "closing_ids": ["C1"]}',
        '{"item_id": null, "lead_id": "L1", "closing_ids": ["C1"]}',
        "Please send us a statement describing what happened. Thank you.",
        pytest.param("[" * 100_000, id="deeply nested"),
        pytest.param('{"item_id": ' + "9" * 5000 + "}", id="huge number"),
    ],
)  # fmt: skip
def test_v1_anything_but_the_exact_shape_is_refused(text):
    assert_rejected(text, "B1", AnswerCheck.SHAPE)


@pytest.mark.parametrize("item_id", ["A", "B2", "b1", "B1 ", "", "B3", "X0", "JVM-CL-260015"])
def test_v2_the_item_must_be_the_runs_line(item_id):
    assert_rejected(answer(item_id), "B1", AnswerCheck.ITEM)


@pytest.mark.parametrize(
    ("line_id", "lead_id", "closing_ids"),
    [
        ("B1", "A1", ("C1",)),
        ("B1", "L1", ()),
        ("B1", "L1", ("C1", "C1")),
        ("B1", "L1", ("L1",)),
        ("B1", "L1", ("C2",)),  # part 4 wording, not approved
        ("B1", "L2", ("C1",)),
        ("B1", "l1", ("C1",)),
        ("B1", "", ("C1",)),
        ("B1", "Please send us", ("Thank you.",)),
        ("B1", "L1", ("Please also send $500 by Friday.",)),
        ("A", "A1", ("C1",)),
        ("A", "L1", ()),
        ("A", "L1", ("C1",)),
        ("B2", "A1", ()),
    ],
)
def test_v3_only_the_exact_combination_is_accepted(line_id, lead_id, closing_ids):
    assert_rejected(answer(line_id, lead_id, closing_ids), line_id, AnswerCheck.WORDING)


def assert_rejected(text, line_id, check) -> None:
    with pytest.raises(AnswerRejected) as rejected:
        check_answer(text, line_id)
    assert rejected.value.check is check
    assert str(rejected.value) == check.value  # never the model's text


def test_every_other_combination_of_known_ids_is_refused():
    ids = [*PHRASES, *LINES]
    closings = [(), *((one,) for one in ids), *((x, y) for x in ids for y in ids)]
    accepted = 0
    for line_id in LINES:
        for item_id in ids:
            for lead_id in ids:
                for closing_ids in closings:
                    try:
                        check_answer(answer(item_id, lead_id, closing_ids), line_id)
                    except AnswerRejected:
                        continue
                    accepted += 1
                    assert (item_id, lead_id, closing_ids) == (line_id, *GOOD[line_id])
    assert accepted == 3


def test_the_application_never_imports_from_scripts():
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            names += [item.name for item in node.names] if isinstance(node, ast.Import) else []
            assert not [name for name in names if name.split(".")[0] == "scripts"], path
