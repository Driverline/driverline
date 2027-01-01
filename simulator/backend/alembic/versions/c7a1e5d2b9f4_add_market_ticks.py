"""add market ticks

Revision ID: c7a1e5d2b9f4
Revises: 9fc3cc18bbb8
Create Date: 2026-12-19 12:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c7a1e5d2b9f4'
down_revision: Union[str, None] = '9fc3cc18bbb8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('sim_datasets') as batch_op:
        batch_op.add_column(
            sa.Column('tick_count', sa.Integer(), nullable=False, server_default='0')
        )
        batch_op.add_column(sa.Column('tick_storage_uri', sa.String(length=512), nullable=True))
    op.create_table(
        'sim_market_ticks',
        sa.Column('dataset_id', sa.String(length=36), nullable=False),
        sa.Column('tick_time', sa.DateTime(timezone=True), nullable=False),
        sa.Column('price', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['dataset_id'], ['sim_datasets.id']),
        sa.PrimaryKeyConstraint('dataset_id', 'tick_time'),
    )


def downgrade() -> None:
    op.drop_table('sim_market_ticks')
    with op.batch_alter_table('sim_datasets') as batch_op:
        batch_op.drop_column('tick_storage_uri')
        batch_op.drop_column('tick_count')
