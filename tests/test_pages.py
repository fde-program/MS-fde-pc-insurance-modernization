from __future__ import annotations

import re

from tests.conftest import choose_role


def test_role_specific_navigation_and_permission_state(client):
    choose_role(client, "maya.chen")
    service_page = client.get("/claims/JVM-CL-260014")
    assert "Record human decision" not in service_page.text
    assert "Read-only for policy service representative" in service_page.text

    choose_role(client, "eli.brooks")
    adjuster_page = client.get("/claims/JVM-CL-260014")
    assert "Update claim state" in adjuster_page.text
    assert "System evidence" not in adjuster_page.text

    choose_role(client, "theo.martin")
    technical_page = client.get("/")
    assert "System evidence" in technical_page.text


def test_empty_error_and_not_found_states(client):
    choose_role(client, "maya.chen")
    empty = client.get("/policies?q=does-not-exist")
    assert "No policies match that search" in empty.text
    missing = client.get("/policies/JVM-HO-00000")
    assert missing.status_code == 404
    assert "Policy not found" in missing.text


def test_evidence_form_remains_available_without_javascript(client):
    choose_role(client, "maya.chen")
    response = client.get("/claims/JVM-CL-260014")
    form = re.search(r'<form id="evidence-form"[^>]*>', response.text)
    assert form is not None
    assert "data-disclosure-panel" in form.group()
    assert " hidden" not in form.group()


def test_claim_and_policy_links_resolve(client):
    choose_role(client, "maya.chen")
    for path in (
        "/",
        "/policies",
        "/policies/JVM-HO-20481",
        "/claims",
        "/claims/JVM-CL-260014",
        "/claims/new",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
