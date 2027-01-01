from __future__ import annotations

import pytest

from app import models
from tests.conftest import make_user


def _login(client, display_name="Phase2 tester"):
    response = client.post("/api/auth/dev-login", json={"display_name": display_name})
    assert response.status_code == 200, response.text
    return response


def _grant_role(db, subject="demo-user", role="instructor"):
    from sqlalchemy import select

    user = db.scalar(
        select(models.SimUser).where(
            models.SimUser.provider == "dev",
            models.SimUser.external_subject == subject,
        )
    )
    if user is None:
        user = make_user(db, subject=subject)
    if db.scalar(
        select(models.SimUserRole).where(
            models.SimUserRole.user_id == user.id, models.SimUserRole.role == role
        )
    ) is None:
        db.add(models.SimUserRole(user_id=user.id, role=role))
        db.commit()
    return user


def test_class_creation_requires_instructor(client, db):
    _login(client)
    denied = client.post(
        "/api/classes",
        headers={"X-Sim-Request": "1"},
        json={"name": "Denied class"},
    )
    assert denied.status_code == 403

    _grant_role(db, role="instructor")
    allowed = client.post(
        "/api/classes",
        headers={"X-Sim-Request": "1"},
        json={"name": "Allowed class", "description": "Test class"},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["class"]["name"] == "Allowed class"


def test_assignment_lifecycle_and_grading(client, db):
    _login(client)
    _grant_role(db, role="instructor")

    created_class = client.post(
        "/api/classes",
        headers={"X-Sim-Request": "1"},
        json={"name": "Trading class"},
    ).json()["class"]
    class_id = created_class["id"]

    assignment = client.post(
        f"/api/classes/{class_id}/assignments",
        headers={"X-Sim-Request": "1"},
        json={
            "title": "First assignment",
            "instrument_key": "v10",
            "rules": {"max_daily_loss_pct": 5},
            "simulation_settings": {"starting_balance": 10000},
        },
    )
    assert assignment.status_code == 200, assignment.text
    assignment_id = assignment.json()["assignment"]["id"]

    published = client.post(
        f"/api/assignments/{assignment_id}/publish",
        headers={"X-Sim-Request": "1"},
    )
    assert published.status_code == 200, published.text

    # Student participates.
    _login(client, display_name="Student one")
    participated = client.post(
        f"/api/assignments/{assignment_id}/participate",
        headers={"X-Sim-Request": "1"},
    )
    assert participated.status_code == 200, participated.text
    session_id = participated.json()["session"]["session"]["id"]

    # A non-instructor cannot manipulate the assignment clock.
    from sqlalchemy import delete

    db.execute(delete(models.SimUserRole).where(models.SimUserRole.role == "instructor"))
    db.commit()
    clock = client.post(
        f"/api/sessions/{session_id}/clock",
        headers={"X-Sim-Request": "1"},
        json={"action": "resume", "request_id": "student-clock"},
    )
    assert clock.status_code == 403
    db.add(models.SimUserRole(user_id=db.scalar(__import__("sqlalchemy").select(models.SimUser).where(models.SimUser.external_subject == "demo-user")).id, role="instructor"))
    db.commit()

    submitted = client.post(
        f"/api/assignments/{assignment_id}/submit",
        headers={"X-Sim-Request": "1"},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["automated_score"] is not None

    # Submitted session is read-only.
    order = client.post(
        f"/api/sessions/{session_id}/orders",
        headers={"X-Sim-Request": "1"},
        json={"side": "buy", "order_type": "market", "volume": 0.1},
    )
    assert order.status_code == 409

    # Instructor grades manually.
    _login(client, display_name="Phase2 tester")
    _grant_role(db, role="instructor")
    submissions = client.get(f"/api/assignments/{assignment_id}/submissions")
    assert submissions.status_code == 200
    attempt_id = submissions.json()[0]["attempt_id"]
    graded = client.post(
        f"/api/assignments/{assignment_id}/attempts/{attempt_id}/grade",
        headers={"X-Sim-Request": "1"},
        json={"manual_score": 42.0, "feedback": "Reviewed"},
    )
    assert graded.status_code == 200, graded.text
    assert graded.json()["final_score"] == 42.0

    report = client.get(f"/api/assignments/{assignment_id}/report")
    assert report.status_code == 200
    assert report.json()["graded"] == 1


def test_journal_and_dashboards(client, db):
    _login(client)
    _grant_role(db, role="instructor")
    classroom = client.post(
        "/api/classes",
        headers={"X-Sim-Request": "1"},
        json={"name": "Journal class"},
    ).json()["class"]
    assignment = client.post(
        f"/api/classes/{classroom['id']}/assignments",
        headers={"X-Sim-Request": "1"},
        json={"title": "Journal assignment", "instrument_key": "eurusd"},
    ).json()["assignment"]
    client.post(f"/api/assignments/{assignment['id']}/publish", headers={"X-Sim-Request": "1"})

    _login(client, display_name="Student two")
    participated = client.post(
        f"/api/assignments/{assignment['id']}/participate",
        headers={"X-Sim-Request": "1"},
    ).json()
    session_id = participated["session"]["session"]["id"]
    journal = client.post(
        f"/api/sessions/{session_id}/journal",
        headers={"X-Sim-Request": "1"},
        json={"entry_type": "note", "content": "Reviewed setup"},
    )
    assert journal.status_code == 200
    entries = client.get(f"/api/sessions/{session_id}/journal")
    assert entries.status_code == 200
    assert len(entries.json()) == 1

    dashboard = client.get("/api/student/dashboard")
    assert dashboard.status_code == 200
    assert any(a["id"] == assignment["id"] for a in dashboard.json()["assignments"])
