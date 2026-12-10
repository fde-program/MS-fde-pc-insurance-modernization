from __future__ import annotations

import json

from app.config import FIXTURES_DIR
from app.db import connect
from app.legacy.polaris import import_extract
from tests.conftest import choose_role

POLARIS = FIXTURES_DIR / "polaris"


def test_reapplying_the_recorded_extract_is_an_idempotent_noop(app):
    result = import_extract(app.state.settings.database_path, POLARIS / "extract_0042.psv")
    assert result.status == "idempotent"
    with connect(app.state.settings.database_path) as connection:
        count = connection.execute("SELECT COUNT(*) AS count FROM mirror_extracts").fetchone()
    assert count["count"] == 1


def test_stale_extract_is_rejected_whole_and_recorded(app):
    result = import_extract(app.state.settings.database_path, POLARIS / "extract_0041.psv")
    assert result.status == "rejected"
    assert "Stale extract" in result.reason
    with connect(app.state.settings.database_path) as connection:
        reject = connection.execute(
            "SELECT * FROM mirror_import_rejects WHERE sequence = 41"
        ).fetchone()
        holder = connection.execute(
            "SELECT holder_name FROM policies WHERE policy_number = 'JVM-HO-20481'"
        ).fetchone()
    assert reject is not None and reject["line_number"] == 0
    assert holder["holder_name"] == "Avery Holloway"


def test_sequence_gap_is_rejected(app, tmp_path):
    gapped = tmp_path / "extract_0045.psv"
    gapped.write_text(
        "H|POLEXTR|0045|20261101T020000Z|0\nT|0\n",
        encoding="utf-8",
    )
    result = import_extract(app.state.settings.database_path, gapped)
    assert result.status == "rejected"
    assert "Sequence gap" in result.reason


def test_trailer_mismatch_rejects_the_file_without_consuming_the_sequence(app, tmp_path):
    truncated = tmp_path / "extract_0043.psv"
    truncated.write_text(
        "H|POLEXTR|0043|20261030T020000Z|2\n"
        "P|JVM-HO-20481|HOLLOWAY, AVERY|418 LANTERN PINE ROAD, ALDER FORK, OR|01012026|12312026"
        "|A|DWEL=43500000|DED=250000\n"
        "T|2\n",
        encoding="utf-8",
    )
    result = import_extract(app.state.settings.database_path, truncated)
    assert result.status == "rejected"
    assert "Trailer count" in result.reason
    # The real nightly file still applies afterwards.
    good = import_extract(app.state.settings.database_path, POLARIS / "extract_0043.psv")
    assert good.status == "applied"


def test_extract_0043_updates_cancels_inserts_and_quarantines(app, client):
    result = import_extract(app.state.settings.database_path, POLARIS / "extract_0043.psv")
    assert result.status == "applied"
    assert result.applied_count == 4
    assert len(result.rejects) == 1
    line_number, _, reason = result.rejects[0]
    assert line_number == 5 and "MMDDYYYY" in reason

    with connect(app.state.settings.database_path) as connection:
        cancelled = connection.execute(
            "SELECT status, mirror_updated_at FROM policies WHERE policy_number = 'JVM-HO-19307'"
        ).fetchone()
        new_policy = connection.execute(
            "SELECT holder_name, coverage_json FROM policies WHERE policy_number = 'JVM-PA-21040'"
        ).fetchone()
        bumped = connection.execute(
            "SELECT coverage_json FROM policies WHERE policy_number = 'JVM-HO-20481'"
        ).fetchone()
        open_claim = connection.execute(
            "SELECT coverage_snapshot_json FROM claims WHERE claim_number = 'JVM-CL-260016'"
        ).fetchone()
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["mirror_updated_at"] == "2026-10-30T02:00:00Z"
    assert new_policy["holder_name"] == "June Okafor"
    assert json.loads(new_policy["coverage_json"])["personal_auto_liability"] == 250000
    assert json.loads(bumped["coverage_json"])["dwelling"] == 435000
    # Invariant: the open claim keeps the coverage frozen at first notice.
    assert json.loads(open_claim["coverage_snapshot_json"])["dwelling"] == 365000

    choose_role(client, "eli.brooks")
    page = client.get("/claims/JVM-CL-260016")
    assert "The live mirror has moved since first notice" in page.text
    assert "now cancelled" in page.text

    # New first notices against the cancelled policy are refused.
    rejected = client.post(
        "/api/v1/fnol",
        json={
            "submissionId": "TB-0100",
            "polNo": "JVM-HO-19307",
            "dtIncident": "10302026",
            "lossCause": "WIND01",
            "lossDesc": "A maple section came down across the detached carport roof panel.",
            "lossLoc": "Detached carport",
        },
        headers={"X-Bridge-Key": "local-dev-bridge-key"},
    )
    assert rejected.status_code == 422
    assert rejected.json()["errCd"] == "NOPOLICY"


def test_operations_panel_reports_mirror_bridge_and_quarantine_state(app, client):
    import_extract(app.state.settings.database_path, POLARIS / "extract_0043.psv")
    choose_role(client, "theo.martin")
    page = client.get("/system")
    assert "extract_0043.psv" in page.text
    assert "Quarantined rows" in page.text
    assert "not MMDDYYYY" in page.text
    assert "payment-instruction/v1" in page.text
    assert "evidence-sha256-backfill" in page.text
