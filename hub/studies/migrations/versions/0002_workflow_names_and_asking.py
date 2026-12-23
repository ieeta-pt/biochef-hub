"""a workflow's name and drawing, and when its nodes were asked

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('workflows', schema=None) as batch_op:
        batch_op.add_column(sa.Column('about', sa.LargeBinary(), nullable=True))
        batch_op.add_column(sa.Column('asked_at', sa.DateTime(timezone=True), nullable=True))
    # Before this, every workflow went to its nodes when it was added.
    op.execute("UPDATE workflows SET asked_at = stored_at")


def downgrade() -> None:
    with op.batch_alter_table('workflows', schema=None) as batch_op:
        batch_op.drop_column('asked_at')
        batch_op.drop_column('about')
