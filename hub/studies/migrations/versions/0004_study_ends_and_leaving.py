"""ending a study before its date, and members who left

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('study_ends',
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('version_ends_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id', 'version'], ['versions.study_id', 'versions.version'],
                            ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('study_id', 'version')
    )
    with op.batch_alter_table('study_ends', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_study_ends_version_ends_at'), ['version_ends_at'],
                              unique=False)

    with op.batch_alter_table('join_requests', schema=None) as batch_op:
        batch_op.add_column(sa.Column('left_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('join_requests', schema=None) as batch_op:
        batch_op.drop_column('left_at')
    op.drop_table('study_ends')
