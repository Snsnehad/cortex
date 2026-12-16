"""index processing jobs by organization and finish time

Revision ID: c4e8a1f2b6d3
Revises: 5b1f0c3d2e91
Create Date: 2026-12-16 08:00:00.000000+00:00

TASK-14.06: the documents report (GET /orgs/{org_id}/analytics/documents) filters one
organization's jobs by finish time. No index started with organization_id, so PostgreSQL
read every organization's jobs (a sequential scan found by scripts/db_analysis.py). Written
by hand; the drift and stairway tests check it against the models.

A plain CREATE INDEX blocks writes to processing_jobs while it builds; the table holds one
row per processed document, so this takes well under a second at this project's scale.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e8a1f2b6d3"
down_revision: str | Sequence[str] | None = "5b1f0c3d2e91"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_processing_jobs_organization_id_finished_at",
        "processing_jobs",
        ["organization_id", "finished_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_processing_jobs_organization_id_finished_at", table_name="processing_jobs"
    )
