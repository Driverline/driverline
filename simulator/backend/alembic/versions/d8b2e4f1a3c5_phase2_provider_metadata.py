"""add provider metadata and phase 2 classroom tables

Revision ID: d8b2e4f1a3c5
Revises: c7a1e5d2b9f4
Create Date: 2026-12-19 18:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d8b2e4f1a3c5"
down_revision: Union[str, None] = "c7a1e5d2b9f4"
branch_labels: Union[Sequence[str], None] = None
depends_on: Union[Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("sim_datasets") as batch_op:
        batch_op.add_column(
            sa.Column("provider_category", sa.String(length=32), nullable=False, server_default="licensed_historical")
        )
        batch_op.add_column(
            sa.Column("licence_reference", sa.String(length=255), nullable=False, server_default="unspecified")
        )
        batch_op.add_column(
            sa.Column("permitted_usage", sa.String(length=64), nullable=False, server_default="replay_education")
        )
        batch_op.add_column(
            sa.Column("retention_classification", sa.String(length=32), nullable=False, server_default="permanent_licensed")
        )
        batch_op.add_column(sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "sim_classes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("instructor_user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["instructor_user_id"], ["sim_users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sim_classes_instructor_user_id", "sim_classes", ["instructor_user_id"])

    op.create_table(
        "sim_class_members",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("class_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("invited_by", sa.String(length=36), nullable=True),
        sa.Column("invited_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["class_id"], ["sim_classes.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["sim_users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("class_id", "user_id", name="uq_sim_class_member"),
    )
    op.create_index("ix_sim_class_members_class_id", "sim_class_members", ["class_id"])
    op.create_index("ix_sim_class_members_user_id", "sim_class_members", ["user_id"])

    op.create_table(
        "sim_assignments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("class_id", sa.String(length=36), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("is_template", sa.Boolean(), nullable=False),
        sa.Column("template_name", sa.String(length=120), nullable=True),
        sa.Column("instrument_id", sa.String(length=36), nullable=True),
        sa.Column("dataset_id", sa.String(length=36), nullable=True),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("constraints", sa.JSON(), nullable=False),
        sa.Column("simulation_settings", sa.JSON(), nullable=False),
        sa.Column("grading_policy", sa.JSON(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["class_id"], ["sim_classes.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["sim_users.id"]),
        sa.ForeignKeyConstraint(["instrument_id"], ["sim_instruments.id"]),
        sa.ForeignKeyConstraint(["dataset_id"], ["sim_datasets.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sim_assignments_class_id", "sim_assignments", ["class_id"])

    op.create_table(
        "sim_assignment_attempts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("assignment_id", sa.String(length=36), nullable=False),
        sa.Column("student_user_id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("automated_score", sa.Float(), nullable=True),
        sa.Column("manual_score", sa.Float(), nullable=True),
        sa.Column("final_score", sa.Float(), nullable=True),
        sa.Column("auto_graded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manual_graded_by", sa.String(length=36), nullable=True),
        sa.Column("manual_graded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("feedback", sa.Text(), nullable=True),
        sa.Column("grading_version", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["assignment_id"], ["sim_assignments.id"]),
        sa.ForeignKeyConstraint(["student_user_id"], ["sim_users.id"]),
        sa.ForeignKeyConstraint(["session_id"], ["sim_sessions.id"]),
        sa.ForeignKeyConstraint(["manual_graded_by"], ["sim_users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("assignment_id", "student_user_id", name="uq_sim_assignment_attempt"),
    )
    op.create_index("ix_sim_assignment_attempts_assignment_id", "sim_assignment_attempts", ["assignment_id"])
    op.create_index("ix_sim_assignment_attempts_student_user_id", "sim_assignment_attempts", ["student_user_id"])

    op.create_table(
        "sim_journal_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("entry_type", sa.String(length=24), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sim_sessions.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["sim_users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sim_journal_entries_session_id", "sim_journal_entries", ["session_id"])
    op.create_index("ix_sim_journal_entries_user_id", "sim_journal_entries", ["user_id"])

    # Add the sessions link after sim_assignment_attempts exists. PostgreSQL
    # rejects a foreign key that references a table created later.
    with op.batch_alter_table("sim_sessions") as batch_op:
        batch_op.add_column(sa.Column("assignment_attempt_id", sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            "fk_sim_sessions_assignment_attempt",
            "sim_assignment_attempts",
            ["assignment_attempt_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("sim_sessions") as batch_op:
        batch_op.drop_constraint("fk_sim_sessions_assignment_attempt", type_="foreignkey")
        batch_op.drop_column("assignment_attempt_id")

    op.drop_table("sim_journal_entries")
    op.drop_table("sim_assignment_attempts")
    op.drop_table("sim_assignments")
    op.drop_table("sim_class_members")
    op.drop_table("sim_classes")

    with op.batch_alter_table("sim_datasets") as batch_op:
        batch_op.drop_column("retention_expires_at")
        batch_op.drop_column("retention_classification")
        batch_op.drop_column("permitted_usage")
        batch_op.drop_column("licence_reference")
        batch_op.drop_column("provider_category")
