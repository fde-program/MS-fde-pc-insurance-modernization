from __future__ import annotations

from app.db import connect
from app.seed import ACTORS, CLAIMS, EVIDENCE, POLICIES, seed_database


def test_seed_is_deterministic_after_mutation(app, client):
    with connect(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE claims SET summary = 'changed locally' WHERE claim_number = 'JVM-CL-260014'"
        )
        connection.commit()
    seed_database(app.state.settings.database_path, force=True)
    with connect(app.state.settings.database_path) as connection:
        counts = {
            "actors": connection.execute("SELECT COUNT(*) FROM actors").fetchone()[0],
            "policies": connection.execute("SELECT COUNT(*) FROM policies").fetchone()[0],
            "claims": connection.execute("SELECT COUNT(*) FROM claims").fetchone()[0],
            "evidence": connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],
        }
        summary = connection.execute(
            "SELECT summary FROM claims WHERE claim_number = 'JVM-CL-260014'"
        ).fetchone()[0]
    assert counts == {
        "actors": len(ACTORS),
        "policies": len(POLICIES),
        "claims": len(CLAIMS),
        "evidence": len(EVIDENCE),
    }
    assert summary.startswith("A wind-thrown branch")
