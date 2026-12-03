"""add answer outcome to messages

Revision ID: 5b1f0c3d2e91
Revises: aae2799d9129
Create Date: 2026-12-03 07:00:00.000000+00:00

TASK-11.02 (owner's decision 2026-12-03): completed assistant messages record whether they
answered, said "not found" or were withheld, and whether an answer cited no supplied source.
Both are NULL for user messages and failed answers. Written by hand (the developer database
was one revision behind, so autogenerate could not run); the drift and stairway tests check
it against the models.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b1f0c3d2e91"
down_revision: str | Sequence[str] | None = "aae2799d9129"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column(
            "answer_status",
            sa.Enum(
                "ANSWERED",
                "NOT_FOUND",
                "WITHHELD",
                name="answer_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=True,
        ),
    )
    op.add_column("messages", sa.Column("no_valid_citations", sa.Boolean(), nullable=True))
    op.create_check_constraint(
        op.f("ck_messages_answer_fields_assistant_only"),
        "messages",
        "role = 'ASSISTANT' OR (answer_status IS NULL AND no_valid_citations IS NULL)",
    )


def downgrade() -> None:
    # Every migration must be reversible: the stairway test runs upgrade/downgrade/upgrade
    # for each revision.
    op.drop_constraint(
        op.f("ck_messages_answer_fields_assistant_only"), "messages", type_="check"
    )
    op.drop_column("messages", "no_valid_citations")
    op.drop_column("messages", "answer_status")
