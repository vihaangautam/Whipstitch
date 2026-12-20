"""The report must survive a lost disk: Render wipes it on every restart and deploy."""
import pytest
from sqlalchemy import delete

from app.db.models import DealDiagnostic, EvidenceQuote, MEDPICCScore
from app.db.session import AsyncSessionLocal


@pytest.mark.asyncio
async def test_report_is_rebuilt_from_the_database(async_client, workspace_factory):
    ws = await workspace_factory("report", with_deal=True)
    deal_id = ws.deal_ids[0]
    async with AsyncSessionLocal() as session:
        diag = DealDiagnostic(
            deal_id=deal_id, tenant_id=ws.tenant_id, transcript_text="t", overall_score=72,
            deal_category="Advance", next_best_action="Book the CFO call", model_used="m",
            closure_if_addressed={"likelihood_range": "70-80%", "rationale": "r"},
            closure_if_ignored={"likelihood_range": "10-20%", "rationale": "r"},
            pdf_report_path="/gone/after/restart/diagnostic.html",
        )
        session.add(diag)
        await session.flush()
        score = MEDPICCScore(diagnostic_id=diag.id, box_name="Champion", score=9, max_score=15, rating="Moderate")
        session.add(score)
        await session.flush()
        session.add(EvidenceQuote(score_id=score.id, person_name="Priya", quote="We need this live by March"))
        await session.commit()

    try:
        await _check(async_client, workspace_factory, ws, deal_id)
    finally:
        # The fixture's teardown removes diagnostics in bulk; Postgres refuses while scores
        # and quotes (no ON DELETE CASCADE) still point at them.
        async with AsyncSessionLocal() as session:
            await session.execute(delete(EvidenceQuote).where(EvidenceQuote.score_id == score.id))
            await session.execute(delete(MEDPICCScore).where(MEDPICCScore.id == score.id))
            await session.commit()


async def _check(async_client, workspace_factory, ws, deal_id):
    resp = await async_client.get(f"/v1/deals/{deal_id}/medpicc/pdf", headers=ws.headers)
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    for text in ("report Deal", "Book the CFO call", "We need this live by March", "70-80%"):
        assert text in resp.text

    outsider = await workspace_factory("outsider")
    assert (await async_client.get(f"/v1/deals/{deal_id}/medpicc/pdf", headers=outsider.headers)).status_code == 404


@pytest.mark.asyncio
async def test_report_escapes_transcript_and_llm_text():
    """Quotes are verbatim transcript text and the rest is LLM or rep input: none of it may
    become markup in the report."""
    from app.services.reporting.pdf_generator import pdf_generator

    attack = '<script>alert(1)</script><img src=x onerror=alert(2)>'
    html = pdf_generator.generate_html_report(
        deal_name=attack, company_name=attack, overall_score=50, deal_category=attack,
        next_best_action=attack, follow_up_email={"subject": attack, "body_content": attack},
        closure_likelihood={"if_addressed": {"rationale": attack}, "if_ignored": {"likelihood_range": attack}},
        seller_summary={}, model_used=attack,
        boxes=[{"box": attack, "rating": attack, "notes": attack, "coaching_questions": [attack],
                "evidence_quotes": [{"quote": attack, "person_name": attack}]}],
    )
    assert "<script" not in html and "<img" not in html
    assert html.count("&lt;script&gt;alert(1)&lt;/script&gt;") == 16  # every field, deal name twice
