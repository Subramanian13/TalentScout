"""initial persistent schema"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
JSONType = sa.JSON().with_variant(postgresql.JSONB(), 'postgresql')
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('idempotency_records',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('scope', sa.String(length=300), nullable=False),
    sa.Column('key', sa.String(length=200), nullable=False),
    sa.Column('fingerprint', sa.String(length=64), nullable=False),
    sa.Column('response_status', sa.Integer(), nullable=False),
    sa.Column('response_body', JSONType, nullable=False),
    sa.Column('resource_id', sa.String(length=40), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_idempotency_records')),
    sa.UniqueConstraint('scope', 'key', name=op.f('uq_idempotency_records_scope'))
    )
    with op.batch_alter_table('idempotency_records', schema=None) as batch_op:
        batch_op.create_index('ix_idem_created', ['created_at'], unique=False)

    op.create_table('recruiting_sessions',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('owner_id', sa.String(length=120), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=True),
    sa.Column('brief_text', sa.Text(), nullable=False),
    sa.Column('state', sa.String(length=40), nullable=False),
    sa.Column('state_version', sa.Integer(), nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=False),
    sa.Column('current_execution_id', sa.String(length=40), nullable=True),
    sa.Column('active_proposal_id', sa.String(length=40), nullable=True),
    sa.Column('pending_change_id', sa.String(length=40), nullable=True),
    sa.Column('last_error', sa.String(length=500), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.Column('expires_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recruiting_sessions'))
    )
    with op.batch_alter_table('recruiting_sessions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_recruiting_sessions_owner_id'), ['owner_id'], unique=False)
        batch_op.create_index('ix_sessions_owner_created', ['owner_id', 'created_at'], unique=False)
        batch_op.create_index('ix_sessions_state_expiry', ['state', 'expires_at'], unique=False)

    op.create_table('trace_events',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('execution_id', sa.String(length=40), nullable=True),
    sa.Column('job_id', sa.String(length=40), nullable=True),
    sa.Column('event_type', sa.String(length=30), nullable=False),
    sa.Column('step', sa.Integer(), nullable=True),
    sa.Column('action', sa.String(length=80), nullable=False),
    sa.Column('summary', sa.String(length=400), nullable=False),
    sa.Column('payload', JSONType, nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=True),
    sa.Column('candidate_counts', JSONType, nullable=True),
    sa.Column('model_id', sa.String(length=80), nullable=True),
    sa.Column('usage', JSONType, nullable=True),
    sa.Column('latency_ms', sa.Float(), nullable=True),
    sa.Column('error', sa.String(length=300), nullable=True),
    sa.Column('stop_reason', sa.String(length=80), nullable=True),
    sa.Column('actor', sa.String(length=120), nullable=True),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trace_events'))
    )
    with op.batch_alter_table('trace_events', schema=None) as batch_op:
        batch_op.create_index('ix_trace_execution_id', ['execution_id', 'id'], unique=False)
        batch_op.create_index('ix_trace_session_id', ['session_id', 'id'], unique=False)

    op.create_table('agent_executions',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('parent_execution_id', sa.String(length=40), nullable=True),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('mode', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=40), nullable=False),
    sa.Column('limits', JSONType, nullable=False),
    sa.Column('usage', JSONType, nullable=False),
    sa.Column('steps', sa.Integer(), nullable=False),
    sa.Column('stop_reason', sa.String(length=80), nullable=True),
    sa.Column('error', sa.String(length=500), nullable=True),
    sa.Column('cancel_requested', sa.Boolean(), nullable=False),
    sa.Column('state_version', sa.Integer(), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('created_by', sa.String(length=120), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('started_at', sa.DateTime(), nullable=True),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_agent_executions_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_executions'))
    )
    with op.batch_alter_table('agent_executions', schema=None) as batch_op:
        batch_op.create_index('ix_executions_session_created', ['session_id', 'created_at'], unique=False)
        batch_op.create_index('ix_executions_status', ['status'], unique=False)

    op.create_table('assessment_results',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('profile_id', sa.String(length=80), nullable=False),
    sa.Column('profile_version', sa.Integer(), nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=False),
    sa.Column('assessment_hash', sa.String(length=64), nullable=False),
    sa.Column('eligibility', sa.String(length=20), nullable=False),
    sa.Column('data', JSONType, nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_assessment_results_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_assessment_results')),
    sa.UniqueConstraint('session_id', 'profile_id', 'assessment_hash', name=op.f('uq_assessment_results_session_id'))
    )
    with op.batch_alter_table('assessment_results', schema=None) as batch_op:
        batch_op.create_index('ix_assessments_session_req', ['session_id', 'requirement_version'], unique=False)

    op.create_table('recruiter_feedback',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('execution_id', sa.String(length=40), nullable=True),
    sa.Column('author_id', sa.String(length=120), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('kind', sa.String(length=30), nullable=False),
    sa.Column('requirement_change_id', sa.String(length=40), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_recruiter_feedback_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recruiter_feedback'))
    )
    with op.batch_alter_table('recruiter_feedback', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_recruiter_feedback_session_id'), ['session_id'], unique=False)

    op.create_table('requirement_changes',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('base_version', sa.Integer(), nullable=False),
    sa.Column('operation', JSONType, nullable=False),
    sa.Column('proposed_requirements', JSONType, nullable=False),
    sa.Column('effect', JSONType, nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('requested_by', sa.String(length=120), nullable=False),
    sa.Column('decided_by', sa.String(length=120), nullable=True),
    sa.Column('resulting_version', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_requirement_changes_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_requirement_changes'))
    )
    with op.batch_alter_table('requirement_changes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_requirement_changes_session_id'), ['session_id'], unique=False)

    op.create_table('requirement_versions',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('requirements', JSONType, nullable=False),
    sa.Column('mandatory_fingerprint', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=40), nullable=False),
    sa.Column('change_id', sa.String(length=40), nullable=True),
    sa.Column('created_by', sa.String(length=120), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_requirement_versions_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_requirement_versions')),
    sa.UniqueConstraint('session_id', 'version', name=op.f('uq_requirement_versions_session_id'))
    )
    op.create_table('agent_checkpoints',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('execution_id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=False),
    sa.Column('node', sa.String(length=40), nullable=False),
    sa.Column('job_id', sa.String(length=40), nullable=True),
    sa.Column('state', JSONType, nullable=False),
    sa.Column('state_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['execution_id'], ['agent_executions.id'], name=op.f('fk_agent_checkpoints_execution_id_agent_executions')),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_agent_checkpoints_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_checkpoints')),
    sa.UniqueConstraint('execution_id', 'sequence', name=op.f('uq_agent_checkpoints_execution_id'))
    )
    with op.batch_alter_table('agent_checkpoints', schema=None) as batch_op:
        batch_op.create_index('ix_checkpoints_session', ['session_id', 'created_at'], unique=False)

    op.create_table('clarifications',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('execution_id', sa.String(length=40), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('question', sa.String(length=500), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('response', sa.Text(), nullable=True),
    sa.Column('answered_by', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('answered_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['execution_id'], ['agent_executions.id'], name=op.f('fk_clarifications_execution_id_agent_executions')),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_clarifications_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_clarifications'))
    )
    with op.batch_alter_table('clarifications', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_clarifications_session_id'), ['session_id'], unique=False)

    op.create_table('execution_jobs',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('execution_id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('reason', sa.String(length=40), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('max_attempts', sa.Integer(), nullable=False),
    sa.Column('claimed_by', sa.String(length=80), nullable=True),
    sa.Column('lease_expires_at', sa.DateTime(), nullable=True),
    sa.Column('available_at', sa.DateTime(), nullable=False),
    sa.Column('deadline_seconds', sa.Float(), nullable=False),
    sa.Column('error', sa.String(length=500), nullable=True),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['execution_id'], ['agent_executions.id'], name=op.f('fk_execution_jobs_execution_id_agent_executions')),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_execution_jobs_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_execution_jobs'))
    )
    with op.batch_alter_table('execution_jobs', schema=None) as batch_op:
        batch_op.create_index('ix_jobs_execution', ['execution_id'], unique=False)
        batch_op.create_index('ix_jobs_pending', ['status', 'available_at'], unique=False)
        batch_op.create_index('uq_jobs_one_active_per_session', ['session_id'], unique=True, sqlite_where=sa.text("status IN ('PENDING','RUNNING')"), postgresql_where=sa.text("status IN ('PENDING','RUNNING')"))

    op.create_table('shortlist_proposals',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('execution_id', sa.String(length=40), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('summary', JSONType, nullable=False),
    sa.Column('stop_reason', sa.String(length=80), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decision_reason', sa.String(length=300), nullable=True),
    sa.ForeignKeyConstraint(['execution_id'], ['agent_executions.id'], name=op.f('fk_shortlist_proposals_execution_id_agent_executions')),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_shortlist_proposals_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_shortlist_proposals')),
    sa.UniqueConstraint('session_id', 'version', name=op.f('uq_shortlist_proposals_session_id'))
    )
    with op.batch_alter_table('shortlist_proposals', schema=None) as batch_op:
        batch_op.create_index('ix_proposals_session_status', ['session_id', 'status'], unique=False)

    op.create_table('approval_records',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('proposal_id', sa.String(length=40), nullable=False),
    sa.Column('proposal_version', sa.Integer(), nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('candidate_ids', JSONType, nullable=False),
    sa.Column('profile_versions', JSONType, nullable=False),
    sa.Column('assessment_hashes', JSONType, nullable=False),
    sa.Column('approver_id', sa.String(length=120), nullable=False),
    sa.Column('approved_at', sa.DateTime(), nullable=False),
    sa.Column('approval_reference', sa.String(length=80), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('revoked_reason', sa.String(length=300), nullable=True),
    sa.Column('save_status', sa.String(length=20), nullable=False),
    sa.Column('save_attempts', sa.Integer(), nullable=False),
    sa.Column('next_save_attempt_at', sa.DateTime(), nullable=True),
    sa.Column('last_save_error', sa.String(length=300), nullable=True),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.ForeignKeyConstraint(['proposal_id'], ['shortlist_proposals.id'], name=op.f('fk_approval_records_proposal_id_shortlist_proposals')),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_approval_records_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval_records')),
    sa.UniqueConstraint('approval_reference', name=op.f('uq_approval_records_approval_reference')),
    sa.UniqueConstraint('proposal_id', name=op.f('uq_approval_records_proposal_id'))
    )
    with op.batch_alter_table('approval_records', schema=None) as batch_op:
        batch_op.create_index('ix_approvals_pending_save', ['save_status', 'next_save_attempt_at'], unique=False)
        batch_op.create_index('ix_approvals_session', ['session_id'], unique=False)

    op.create_table('proposal_candidates',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('proposal_id', sa.String(length=40), nullable=False),
    sa.Column('rank', sa.Integer(), nullable=False),
    sa.Column('category', sa.String(length=20), nullable=False),
    sa.Column('profile_id', sa.String(length=80), nullable=False),
    sa.Column('profile_version', sa.Integer(), nullable=False),
    sa.Column('assessment_hash', sa.String(length=64), nullable=False),
    sa.Column('score', sa.Float(), nullable=False),
    sa.Column('explanation', sa.String(length=600), nullable=False),
    sa.Column('unresolved', JSONType, nullable=False),
    sa.ForeignKeyConstraint(['proposal_id'], ['shortlist_proposals.id'], name=op.f('fk_proposal_candidates_proposal_id_shortlist_proposals')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_proposal_candidates')),
    sa.UniqueConstraint('proposal_id', 'category', 'profile_id', name=op.f('uq_proposal_candidates_proposal_id'))
    )
    with op.batch_alter_table('proposal_candidates', schema=None) as batch_op:
        batch_op.create_index('ix_pcand_proposal_rank', ['proposal_id', 'category', 'rank'], unique=False)

    op.create_table('approved_shortlists',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('session_id', sa.String(length=40), nullable=False),
    sa.Column('proposal_id', sa.String(length=40), nullable=False),
    sa.Column('approval_id', sa.String(length=40), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('requirement_version', sa.Integer(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('candidate_ids', JSONType, nullable=False),
    sa.Column('profile_versions', JSONType, nullable=False),
    sa.Column('idempotency_key', sa.String(length=200), nullable=False),
    sa.Column('saved_via', sa.String(length=20), nullable=False),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('saved_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['approval_id'], ['approval_records.id'], name=op.f('fk_approved_shortlists_approval_id_approval_records')),
    sa.ForeignKeyConstraint(['proposal_id'], ['shortlist_proposals.id'], name=op.f('fk_approved_shortlists_proposal_id_shortlist_proposals')),
    sa.ForeignKeyConstraint(['session_id'], ['recruiting_sessions.id'], name=op.f('fk_approved_shortlists_session_id_recruiting_sessions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approved_shortlists')),
    sa.UniqueConstraint('approval_id', name=op.f('uq_approved_shortlists_approval_id')),
    sa.UniqueConstraint('proposal_id', name=op.f('uq_approved_shortlists_proposal_id'))
    )
    with op.batch_alter_table('approved_shortlists', schema=None) as batch_op:
        batch_op.create_index('ix_shortlists_session', ['session_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('approved_shortlists', schema=None) as batch_op:
        batch_op.drop_index('ix_shortlists_session')

    op.drop_table('approved_shortlists')
    with op.batch_alter_table('proposal_candidates', schema=None) as batch_op:
        batch_op.drop_index('ix_pcand_proposal_rank')

    op.drop_table('proposal_candidates')
    with op.batch_alter_table('approval_records', schema=None) as batch_op:
        batch_op.drop_index('ix_approvals_session')
        batch_op.drop_index('ix_approvals_pending_save')

    op.drop_table('approval_records')
    with op.batch_alter_table('shortlist_proposals', schema=None) as batch_op:
        batch_op.drop_index('ix_proposals_session_status')

    op.drop_table('shortlist_proposals')
    with op.batch_alter_table('execution_jobs', schema=None) as batch_op:
        batch_op.drop_index('uq_jobs_one_active_per_session', sqlite_where=sa.text("status IN ('PENDING','RUNNING')"), postgresql_where=sa.text("status IN ('PENDING','RUNNING')"))
        batch_op.drop_index('ix_jobs_pending')
        batch_op.drop_index('ix_jobs_execution')

    op.drop_table('execution_jobs')
    with op.batch_alter_table('clarifications', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_clarifications_session_id'))

    op.drop_table('clarifications')
    with op.batch_alter_table('agent_checkpoints', schema=None) as batch_op:
        batch_op.drop_index('ix_checkpoints_session')

    op.drop_table('agent_checkpoints')
    op.drop_table('requirement_versions')
    with op.batch_alter_table('requirement_changes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_requirement_changes_session_id'))

    op.drop_table('requirement_changes')
    with op.batch_alter_table('recruiter_feedback', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_recruiter_feedback_session_id'))

    op.drop_table('recruiter_feedback')
    with op.batch_alter_table('assessment_results', schema=None) as batch_op:
        batch_op.drop_index('ix_assessments_session_req')

    op.drop_table('assessment_results')
    with op.batch_alter_table('agent_executions', schema=None) as batch_op:
        batch_op.drop_index('ix_executions_status')
        batch_op.drop_index('ix_executions_session_created')

    op.drop_table('agent_executions')
    with op.batch_alter_table('trace_events', schema=None) as batch_op:
        batch_op.drop_index('ix_trace_session_id')
        batch_op.drop_index('ix_trace_execution_id')

    op.drop_table('trace_events')
    with op.batch_alter_table('recruiting_sessions', schema=None) as batch_op:
        batch_op.drop_index('ix_sessions_state_expiry')
        batch_op.drop_index('ix_sessions_owner_created')
        batch_op.drop_index(batch_op.f('ix_recruiting_sessions_owner_id'))

    op.drop_table('recruiting_sessions')
    with op.batch_alter_table('idempotency_records', schema=None) as batch_op:
        batch_op.drop_index('ix_idem_created')

    op.drop_table('idempotency_records')
