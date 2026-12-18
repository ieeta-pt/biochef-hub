"""the first tables

Revision ID: 0001
Revises: nothing, the first
"""

import sqlalchemy as sa
from alembic import op

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('studies',
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('draft', sa.LargeBinary(), nullable=False),
    sa.Column('proposer', sa.String(length=600), nullable=False),
    sa.Column('goal', sa.String(length=4000), nullable=False),
    sa.Column('open_to_join', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('delete_after', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('study_id')
    )
    with op.batch_alter_table('studies', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_studies_delete_after'), ['delete_after'], unique=False)
        batch_op.create_index(batch_op.f('ix_studies_proposer'), ['proposer'], unique=False)

    op.create_table('acceptances',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('member', sa.String(length=64), nullable=False),
    sa.Column('person', sa.String(length=600), nullable=False),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('sealed_tokens', sa.LargeBinary(), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['studies.study_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('study_id', 'version', 'member')
    )
    with op.batch_alter_table('acceptances', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_acceptances_study_id'), ['study_id'], unique=False)

    op.create_table('decisions',
    sa.Column('node', sa.String(length=64), nullable=False),
    sa.Column('decision_id', sa.Integer(), nullable=False),
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('subject_type', sa.String(length=32), nullable=False),
    sa.Column('subject_hash', sa.String(length=71), nullable=False),
    sa.Column('action', sa.String(length=16), nullable=False),
    sa.Column('reason', sa.String(length=32), nullable=True),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('signature', sa.String(length=86), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['studies.study_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('node', 'decision_id')
    )
    with op.batch_alter_table('decisions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_decisions_study_id'), ['study_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_decisions_subject_hash'), ['subject_hash'], unique=False)

    op.create_table('join_requests',
    sa.Column('digest', sa.String(length=71), nullable=False),
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('person', sa.String(length=600), nullable=False),
    sa.Column('role', sa.String(length=32), nullable=False),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('accepted', sa.Boolean(), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['studies.study_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('digest'),
    sa.UniqueConstraint('study_id', 'person')
    )
    with op.batch_alter_table('join_requests', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_join_requests_study_id'), ['study_id'], unique=False)

    op.create_table('statements',
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('signature', sa.String(length=86), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['studies.study_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('study_id')
    )
    op.create_table('versions',
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('digest', sa.String(length=71), nullable=False),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['studies.study_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('study_id', 'version'),
    sa.UniqueConstraint('digest')
    )
    op.create_table('workflows',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('study_version', sa.Integer(), nullable=False),
    sa.Column('digest', sa.String(length=71), nullable=False),
    sa.Column('document', sa.LargeBinary(), nullable=False),
    sa.Column('added_by', sa.String(length=600), nullable=False),
    sa.Column('withdrawn', sa.Boolean(), nullable=False),
    sa.Column('stored_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['studies.study_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('study_id', 'digest')
    )
    with op.batch_alter_table('workflows', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_workflows_digest'), ['digest'], unique=False)
        batch_op.create_index(batch_op.f('ix_workflows_study_id'), ['study_id'], unique=False)

    op.create_table('version_nodes',
    sa.Column('study_id', sa.String(length=71), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('node', sa.String(length=64), nullable=False),
    sa.ForeignKeyConstraint(['study_id', 'version'], ['versions.study_id', 'versions.version'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('study_id', 'version', 'node')
    )
    with op.batch_alter_table('version_nodes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_version_nodes_node'), ['node'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('version_nodes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_version_nodes_node'))

    op.drop_table('version_nodes')
    with op.batch_alter_table('workflows', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_workflows_study_id'))
        batch_op.drop_index(batch_op.f('ix_workflows_digest'))

    op.drop_table('workflows')
    op.drop_table('versions')
    op.drop_table('statements')
    with op.batch_alter_table('join_requests', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_join_requests_study_id'))

    op.drop_table('join_requests')
    with op.batch_alter_table('decisions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_decisions_subject_hash'))
        batch_op.drop_index(batch_op.f('ix_decisions_study_id'))

    op.drop_table('decisions')
    with op.batch_alter_table('acceptances', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_acceptances_study_id'))

    op.drop_table('acceptances')
    with op.batch_alter_table('studies', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_studies_proposer'))
        batch_op.drop_index(batch_op.f('ix_studies_delete_after'))

    op.drop_table('studies')
