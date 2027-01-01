"""the same workflow in each version of a study, and which version a decision is for

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None

# Postgres named the first constraint by itself. SQLite gives it no name, so it is found by the
# one this makes from its columns.
BEFORE = 'workflows_study_id_digest_key'
AFTER = 'workflows_study_id_study_version_digest_key'
NAMES = {'uq': '%(table_name)s_%(column_0_N_name)s_key'}


def upgrade() -> None:
    with op.batch_alter_table('workflows', schema=None, naming_convention=NAMES) as batch_op:
        batch_op.drop_constraint(BEFORE, type_='unique')
        batch_op.create_unique_constraint(AFTER, ['study_id', 'study_version', 'digest'])

    with op.batch_alter_table('decisions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('study_version', sa.Integer(), nullable=True))
    # Until now a workflow was in one version of a study only.
    op.execute("UPDATE decisions SET study_version = (SELECT versions.version FROM versions "
               "WHERE versions.study_id = decisions.study_id "
               "AND versions.digest = decisions.subject_hash) "
               "WHERE subject_type = 'study_version'")
    op.execute("UPDATE decisions SET study_version = (SELECT workflows.study_version FROM workflows "
               "WHERE workflows.study_id = decisions.study_id "
               "AND workflows.digest = decisions.subject_hash) "
               "WHERE subject_type = 'workflow_version'")
    with op.batch_alter_table('decisions', schema=None) as batch_op:
        batch_op.alter_column('study_version', existing_type=sa.Integer(), nullable=False)


def downgrade() -> None:
    # Only one of each fits again: the one of the latest version, with what was decided on it.
    op.execute("DELETE FROM decisions WHERE subject_type = 'workflow_version' AND study_version < "
               "(SELECT MAX(workflows.study_version) FROM workflows "
               "WHERE workflows.study_id = decisions.study_id "
               "AND workflows.digest = decisions.subject_hash)")
    op.execute("DELETE FROM workflows WHERE study_version < (SELECT MAX(newer.study_version) "
               "FROM workflows AS newer WHERE newer.study_id = workflows.study_id "
               "AND newer.digest = workflows.digest)")
    with op.batch_alter_table('decisions', schema=None) as batch_op:
        batch_op.drop_column('study_version')
    with op.batch_alter_table('workflows', schema=None, naming_convention=NAMES) as batch_op:
        batch_op.drop_constraint(AFTER, type_='unique')
        batch_op.create_unique_constraint(BEFORE, ['study_id', 'digest'])
