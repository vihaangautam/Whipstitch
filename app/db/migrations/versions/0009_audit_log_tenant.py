"""Tenant on execution audit log rows

Revision ID: 0009_audit_log_tenant
Revises: 0008_tenant_ingest_key
Create Date: 2026-12-20 21:00:00.000000

/v1/analytics/audit-logs returned every tenant's workflow steps because the table had no
owner. Rows written before this have no tenant and are no longer shown to anyone.
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0009_audit_log_tenant"
down_revision: Union[str, None] = "0008_tenant_ingest_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("execution_audit_log", sa.Column("tenant_key", sa.String(64), nullable=True))
    op.create_index("ix_execution_audit_log_tenant_key", "execution_audit_log", ["tenant_key"])


def downgrade() -> None:
    op.drop_index("ix_execution_audit_log_tenant_key", table_name="execution_audit_log")
    op.drop_column("execution_audit_log", "tenant_key")
