"""A second synthetic adjuster with their own claim, for Week 3 tests only (NR-03).

They exist in no seed data and no role picker, so cross-claim denial can be proved
without changing the application. Later tickets reuse this.
"""

from __future__ import annotations

from app.db import transaction

FIRST_ADJUSTER = "eli.brooks"
FIRST_CLAIM = "JVM-CL-260016"
SECOND_ADJUSTER = "sam.rivers"
SECOND_CLAIM = "JVM-CL-990001"


def add_second_adjuster(database_path) -> None:
    """Add the adjuster and a claim assigned to them, copied from FIRST_CLAIM."""
    with transaction(database_path) as connection:
        connection.execute(
            "INSERT INTO actors(id, name, role, title, kind) "
            "VALUES (?, 'Sam Rivers', 'adjuster', 'Claims adjuster', 'person')",
            (SECOND_ADJUSTER,),
        )
        connection.execute(
            """
            INSERT INTO claims(
                claim_number, policy_id, incident_date, loss_type, summary, location,
                coverage_snapshot_json, status, assigned_actor_id, created_by, created_at,
                legacy_case_ref
            )
            SELECT ?, policy_id, incident_date, loss_type, summary, location,
                   coverage_snapshot_json, status, ?, created_by, created_at, 'AS400-990001'
            FROM claims WHERE claim_number = ?
            """,
            (SECOND_CLAIM, SECOND_ADJUSTER, FIRST_CLAIM),
        )


def assign(database_path, claim_number: str, actor_id: str | None) -> None:
    with transaction(database_path) as connection:
        connection.execute(
            "UPDATE claims SET assigned_actor_id = ? WHERE claim_number = ?",
            (actor_id, claim_number),
        )
