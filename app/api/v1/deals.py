"""Deals & MEDDPICC Deal Diagnostic API Router."""
import uuid
from typing import List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import HTMLResponse
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import resolve_tenant
from app.core.temporal_client import get_temporal_client
from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import Deal, DealDiagnostic, EvidenceQuote, MEDPICCScore, Tenant
from app.db.session import get_db_session
from app.models.medpicc_schemas import (
    CreateDealRequest,
    DealDiagnosticResponse,
    DealResponse,
    TranscriptUploadRequest,
    TriggerDiagnoseRequest,
)
from app.services.parsing.document_parser import document_parser
from app.services.reporting.pdf_generator import pdf_generator
from app.workflows.deal_diagnostic_workflow import DealDiagnosticWorkflow

logger = get_logger(__name__)
router = APIRouter(prefix="/v1/deals", tags=["Deal Intelligence & MEDDPICC"])


async def _get_owned_deal(session: AsyncSession, deal_id: str, tenant: Tenant) -> Deal:
    """Loads a deal that belongs to the caller's workspace, or 404s.

    Deals carry call transcripts and buyer evidence quotes — the most sensitive data in the
    product — so every /{deal_id} route must match on tenant, not just the UUID. A bare
    `Deal.id == ...` lookup is a cross-tenant read for anyone who can guess or leak an id.
    """
    try:
        deal_uuid = uuid.UUID(deal_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid deal_id UUID format")

    res = await session.execute(
        select(Deal).where(Deal.id == deal_uuid, Deal.tenant_id == tenant.id)
    )
    deal = res.scalar_one_or_none()
    if not deal:
        raise HTTPException(status_code=404, detail="Deal not found")
    return deal


@router.post("", response_model=DealResponse, status_code=status.HTTP_201_CREATED)
async def create_deal(
    payload: CreateDealRequest,
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """Creates a new deal record for qualification tracking."""
    tenant_uuid = tenant.id

    deal = Deal(
        id=uuid.uuid4(),
        tenant_id=tenant_uuid,
        deal_name=payload.deal_name,
        company_name=payload.company_name,
        domain=payload.domain,
        deal_size=payload.deal_size,
        currency=payload.currency,
        current_stage=payload.current_stage,
    )
    session.add(deal)
    await session.commit()
    logger.info("deal_created", deal_id=str(deal.id), deal_name=deal.deal_name, company=deal.company_name)

    return DealResponse(
        id=str(deal.id),
        tenant_id=tenant.tenant_key,
        deal_name=deal.deal_name,
        company_name=deal.company_name,
        domain=deal.domain,
        deal_size=deal.deal_size,
        currency=deal.currency,
        current_stage=deal.current_stage,
        created_at=str(deal.created_at),
    )


@router.get("", response_model=List[DealResponse])
async def list_deals(
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """Lists all active deals with their latest MEDDPICC diagnostic score and stage."""
    tenant_id = tenant.tenant_key

    deals_res = await session.execute(
        select(Deal).where(Deal.tenant_id == tenant.id).order_by(desc(Deal.created_at))
    )
    deals = deals_res.scalars().all()

    results = []
    for d in deals:
        # Fetch latest diagnostic
        diag_res = await session.execute(
            select(DealDiagnostic)
            .where(DealDiagnostic.deal_id == d.id)
            .order_by(desc(DealDiagnostic.created_at))
            .limit(1)
        )
        latest_diag = diag_res.scalar_one_or_none()

        results.append(
            DealResponse(
                id=str(d.id),
                tenant_id=tenant_id,
                deal_name=d.deal_name,
                company_name=d.company_name,
                domain=d.domain,
                deal_size=d.deal_size,
                currency=d.currency,
                current_stage=d.current_stage,
                latest_score=latest_diag.overall_score if latest_diag else None,
                latest_category=latest_diag.deal_category if latest_diag else None,
                created_at=str(d.created_at),
            )
        )

    return results


@router.post("/{deal_id}/transcript", status_code=status.HTTP_200_OK)
async def upload_transcript(
    deal_id: str,
    file: Optional[UploadFile] = File(None),
    raw_text: Optional[str] = Form(None),
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """Uploads a transcript via file upload (.txt, .vtt, .srt, .docx, .pdf) or raw text."""
    deal = await _get_owned_deal(session, deal_id, tenant)

    if file:
        content_bytes = await file.read()
        parsed_text = document_parser.parse_file(file.filename, content_bytes)
        source = "file_upload"
    elif raw_text:
        parsed_text = document_parser.parse_plain_text(raw_text.encode("utf-8"))
        source = "text_paste"
    else:
        raise HTTPException(status_code=400, detail="Must provide either a transcript file or raw_text")

    word_count = len(parsed_text.split())
    logger.info("transcript_uploaded", deal_id=deal_id, source=source, word_count=word_count)

    return {
        "deal_id": deal_id,
        "status": "uploaded",
        "source": source,
        "word_count": word_count,
        "preview": parsed_text[:300] + ("..." if len(parsed_text) > 300 else ""),
        "full_text": parsed_text,
    }


@router.post("/{deal_id}/diagnose", status_code=status.HTTP_202_ACCEPTED)
async def trigger_diagnose_workflow(
    deal_id: str,
    payload: TriggerDiagnoseRequest,
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """Triggers the DealDiagnosticWorkflow in Temporal or local fallback."""
    deal = await _get_owned_deal(session, deal_id, tenant)

    text_to_analyze = payload.transcript_text or (payload.deal_context or {}).get("transcript_text", "")
    if not text_to_analyze:
        # Check if there is an existing diagnostic transcript to re-run
        diag_res = await session.execute(
            select(DealDiagnostic).where(DealDiagnostic.deal_id == deal.id).order_by(desc(DealDiagnostic.created_at)).limit(1)
        )
        existing_diag = diag_res.scalar_one_or_none()
        if existing_diag:
            text_to_analyze = existing_diag.transcript_text
        else:
            raise HTTPException(status_code=400, detail="No transcript text provided for diagnosis")

    workflow_id = f"medpicc-diag-{deal_id[:8]}-{uuid.uuid4().hex[:6]}"

    wf_payload = {
        "deal_id": str(deal.id),
        "tenant_id": tenant.tenant_key,
        "deal_name": deal.deal_name,
        "company_name": deal.company_name,
        "transcript_text": text_to_analyze,
        "deal_context": payload.deal_context,
        "preferred_model": payload.preferred_model,
    }

    temporal_client = await get_temporal_client()
    if temporal_client:
        try:
            await temporal_client.start_workflow(
                DealDiagnosticWorkflow.run,
                wf_payload,
                id=workflow_id,
                task_queue=settings.TEMPORAL_TASK_QUEUE,
            )
            logger.info("medpicc_workflow_scheduled", workflow_id=workflow_id, deal_id=deal_id)
            return {
                "workflow_id": workflow_id,
                "status": "scheduled",
                "deal_id": deal_id,
                "message": "MEDDPICC Deal Diagnostic workflow triggered successfully.",
            }
        except Exception as e:
            logger.warning("temporal_start_workflow_failed_running_direct", error=str(e))

    # Direct execution fallback: no worker reachable, or start_workflow itself failed
    from app.activities.deal_diagnostic_activity import extract_medpicc_scores_activity, update_crm_deal_stage_activity

    score_res = await extract_medpicc_scores_activity(
        deal_id=str(deal.id),
        tenant_id=tenant.tenant_key,
        deal_name=deal.deal_name,
        company_name=deal.company_name,
        transcript_text=text_to_analyze,
        deal_context=payload.deal_context,
        preferred_model=payload.preferred_model,
    )
    diag_id = score_res["diagnostic_id"]
    qual_data = score_res["qualification_model"]

    await update_crm_deal_stage_activity(str(deal.id), tenant.tenant_key, deal.company_name, qual_data)

    return {
        "workflow_id": "direct-execution",
        "status": "completed",
        "deal_id": deal_id,
        "diagnostic_id": diag_id,
        "overall_score": qual_data.get("overall_qualification_score_0_100"),
        "deal_category": qual_data.get("deal_category"),
    }


async def _boxes(session: AsyncSession, diag: DealDiagnostic) -> list:
    """The diagnostic's MEDDPICC boxes with their verbatim quotes, as stored."""
    scores_res = await session.execute(
        select(MEDPICCScore).where(MEDPICCScore.diagnostic_id == diag.id)
    )
    scores = scores_res.scalars().all()

    boxes_list = []
    for s in scores:
        quotes_res = await session.execute(
            select(EvidenceQuote).where(EvidenceQuote.score_id == s.id)
        )
        quotes = quotes_res.scalars().all()

        boxes_list.append({
            "box": s.box_name,
            "score": s.score,
            "max_score": s.max_score,
            "rating": s.rating,
            "evidence_basis": s.evidence_basis,
            "hard_cap_applied": s.hard_cap_applied,
            "notes": s.notes,
            "missing_evidence": s.missing_evidence,
            "coaching_questions": s.coaching_questions or [],
            "evidence_quotes": [
                {
                    "person_name": q.person_name,
                    "evidence_date": q.evidence_date,
                    "medium": q.medium,
                    "quote": q.quote,
                }
                for q in quotes
            ],
        })

    return boxes_list


@router.get("/{deal_id}/medpicc", response_model=DealDiagnosticResponse)
async def get_medpicc_scorecard(
    deal_id: str,
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """Retrieves the latest parsed MEDDPICC scorecard, verbatim evidence quotes, and coaching questions."""
    deal_uuid = (await _get_owned_deal(session, deal_id, tenant)).id
    diag_res = await session.execute(
        select(DealDiagnostic)
        .where(DealDiagnostic.deal_id == deal_uuid)
        .order_by(desc(DealDiagnostic.created_at))
        .limit(1)
    )
    diag = diag_res.scalar_one_or_none()
    if not diag:
        raise HTTPException(status_code=404, detail="No MEDDPICC diagnostic found for this deal")

    boxes_list = await _boxes(session, diag)

    pdf_url = f"/v1/deals/{deal_id}/medpicc/pdf"

    return DealDiagnosticResponse(
        id=str(diag.id),
        deal_id=str(diag.deal_id),
        overall_score=diag.overall_score,
        deal_category=diag.deal_category,
        next_best_action=diag.next_best_action,
        closure_if_addressed=diag.closure_if_addressed,
        closure_if_ignored=diag.closure_if_ignored,
        top_blocking_boxes=diag.top_blocking_boxes,
        seller_summary=diag.seller_summary,
        follow_up_email={
            "subject": diag.follow_up_email_subject or "",
            "body_content": diag.follow_up_email_body or "",
        },
        boxes=boxes_list,
        model_used=diag.model_used,
        pdf_report_url=pdf_url,
        created_at=str(diag.created_at),
    )


@router.get("/{deal_id}/medpicc/pdf")
async def download_medpicc_pdf(
    deal_id: str,
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """The MEDDPICC report, rebuilt from the stored diagnostic on every request.

    It used to be read from a file written at diagnosis time, which a host with a
    throwaway disk (Render) deletes on every restart and deploy."""
    deal = await _get_owned_deal(session, deal_id, tenant)
    diag_res = await session.execute(
        select(DealDiagnostic)
        .where(DealDiagnostic.deal_id == deal.id)
        .order_by(desc(DealDiagnostic.created_at))
        .limit(1)
    )
    diag = diag_res.scalar_one_or_none()
    if not diag:
        raise HTTPException(status_code=404, detail="No MEDDPICC diagnostic found for this deal")

    html = pdf_generator.generate_html_report(
        deal_name=deal.deal_name,
        company_name=deal.company_name,
        overall_score=diag.overall_score,
        deal_category=diag.deal_category,
        next_best_action=diag.next_best_action,
        follow_up_email={
            "subject": diag.follow_up_email_subject or "",
            "body_content": diag.follow_up_email_body or "",
        },
        closure_likelihood={"if_addressed": diag.closure_if_addressed, "if_ignored": diag.closure_if_ignored},
        seller_summary=diag.seller_summary or {},
        boxes=await _boxes(session, diag),
        model_used=diag.model_used,
    )
    return HTMLResponse(
        content=html,
        headers={
            # Second line of defence behind the escaping: no script runs on the API origin
            # even if a field slips through, and the browser saves rather than renders it.
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "Content-Disposition": f'attachment; filename="medpicc_report_{deal_id[:8]}.html"',
        },
    )


@router.get("/{deal_id}/follow-up")
async def get_follow_up_email(
    deal_id: str,
    session: AsyncSession = Depends(get_db_session),
    tenant: Tenant = Depends(resolve_tenant),
):
    """Retrieves the auto-drafted follow-up email targeting the weakest MEDDPICC box."""
    deal_uuid = (await _get_owned_deal(session, deal_id, tenant)).id
    diag_res = await session.execute(
        select(DealDiagnostic)
        .where(DealDiagnostic.deal_id == deal_uuid)
        .order_by(desc(DealDiagnostic.created_at))
        .limit(1)
    )
    diag = diag_res.scalar_one_or_none()
    if not diag or not diag.follow_up_email_body:
        raise HTTPException(status_code=404, detail="No follow-up email drafted yet")

    return {
        "deal_id": deal_id,
        "subject": diag.follow_up_email_subject,
        "body_content": diag.follow_up_email_body,
    }
