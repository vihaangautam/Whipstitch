import asyncio
import sys
from temporalio.client import Client
from temporalio.worker import Worker

from app.activities.audit_activity import log_execution_step_activity
from app.activities.battlecard_activity import (
    auto_generate_tenant_battlecards_activity,
    classify_account_signal_activity,
    generate_competitor_battlecard_activity,
)
from app.activities.crm_activity import sync_to_crm_activity
from app.activities.deal_diagnostic_activity import (
    extract_medpicc_scores_activity,
    parse_transcript_activity,
    render_medpicc_pdf_activity,
    update_crm_deal_stage_activity,
)
from app.activities.enrichment_activity import enrich_lead_waterfall_activity
from app.activities.meeting_prep_activity import (
    build_champion_kit_activity,
    build_meeting_briefing_activity,
)
from app.activities.outbound_activity import (
    discover_decision_maker_activity,
    discover_prospects_activity,
    disqualify_prospect_gate_activity,
    qualify_outbound_prospect_activity,
    research_prospect_activity,
    stage_prospect_in_crm_activity,
)
from app.activities.qualification_activity import qualify_lead_llm_activity
from app.activities.sla_activity import trigger_sla_escalation_activity
from app.core.config import settings
from app.core.logging import get_logger, setup_logging
from app.db.session import using_sqlite_fallback
from app.workflows.battlecard_workflow import BattlecardWorkflow
from app.workflows.deal_diagnostic_workflow import DealDiagnosticWorkflow
from app.workflows.inbound_lead import WhipstitchLeadWorkflow
from app.workflows.meeting_prep_workflow import MeetingPrepWorkflow
from app.workflows.outbound_workflow import OutboundProspectingWorkflow

logger = get_logger(__name__)


async def require_shared_database() -> None:
    """Exit instead of running on the SQLite fallback.

    The worker runs in its own process, so a fallback SQLite file would be private to it: every
    workflow result would be written where no API instance can read it. Better to crash-loop
    visibly until Postgres is reachable than to lose work silently.
    """
    if await using_sqlite_fallback():
        logger.error(
            "worker_refusing_sqlite_fallback",
            detail="Postgres unreachable; results written now would be invisible to the API. Check DATABASE_URL.",
        )
        raise SystemExit(1)


async def run_worker():
    setup_logging(settings.LOG_LEVEL)
    logger.info(
        "starting_temporal_worker",
        temporal_host=settings.TEMPORAL_HOST,
        namespace=settings.TEMPORAL_NAMESPACE,
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    await require_shared_database()

    client = await Client.connect(
        settings.TEMPORAL_HOST,
        namespace=settings.TEMPORAL_NAMESPACE,
    )

    worker = Worker(
        client,
        task_queue=settings.TEMPORAL_TASK_QUEUE,
        workflows=[
            WhipstitchLeadWorkflow,
            OutboundProspectingWorkflow,
            DealDiagnosticWorkflow,
            BattlecardWorkflow,
            MeetingPrepWorkflow,
        ],
        activities=[
            log_execution_step_activity,
            enrich_lead_waterfall_activity,
            qualify_lead_llm_activity,
            sync_to_crm_activity,
            trigger_sla_escalation_activity,
            discover_prospects_activity,
            disqualify_prospect_gate_activity,
            discover_decision_maker_activity,
            research_prospect_activity,
            qualify_outbound_prospect_activity,
            stage_prospect_in_crm_activity,
            parse_transcript_activity,
            extract_medpicc_scores_activity,
            update_crm_deal_stage_activity,
            render_medpicc_pdf_activity,
            generate_competitor_battlecard_activity,
            auto_generate_tenant_battlecards_activity,
            classify_account_signal_activity,
            build_meeting_briefing_activity,
            build_champion_kit_activity,
        ],
    )

    logger.info("temporal_worker_running")
    await worker.run()




if __name__ == "__main__":
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        logger.info("worker_stopped_by_user")
        sys.exit(0)
