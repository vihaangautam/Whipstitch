"""Buying committee routes.

These run against a real workspace and a real deal rather than a mocked session: every
committee route hangs off a deal id, and since 2026-09-12 each one verifies the deal
belongs to the caller's workspace. A mocked session can't exercise that check.
"""
import logging

import pytest

from app.services.profiling.serper_service import SerperService


@pytest.mark.asyncio
async def test_get_committee_members_empty(async_client, workspace_factory):
    """No fabricated roster when none exist."""
    ws = await workspace_factory("owner", with_deal=True)

    response = await async_client.get(
        f"/v1/deals/{ws.deal_ids[0]}/committee", headers=ws.headers
    )
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.asyncio
async def test_add_and_list_committee_member(async_client, workspace_factory):
    ws = await workspace_factory("owner", with_deal=True)
    deal_id = ws.deal_ids[0]

    created = await async_client.post(
        f"/v1/deals/{deal_id}/committee",
        headers=ws.headers,
        json={
            "name": "Priya Raman",
            "role": "VP Finance",
            "tag": "Budget Owner",
            "status": "Pending",
            "email": "priya@buyer.test",
        },
    )
    assert created.status_code == 201

    listed = await async_client.get(f"/v1/deals/{deal_id}/committee", headers=ws.headers)
    assert listed.status_code == 200
    assert [m["name"] for m in listed.json()] == ["Priya Raman"]


def _fake_search(monkeypatch, *results):
    async def organic(self, query, num=10):
        return list(results)

    monkeypatch.setattr(SerperService, "_organic", organic)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "snippet,found",
    [("CFO at Apex Logistics.", True), ("CFO at Another Firm.", False), ("Intern at Apex Logistics.", False)],
)
async def test_auto_find_returns_only_what_search_supports(
    async_client, workspace_factory, monkeypatch, snippet, found
):
    _fake_search(monkeypatch, {
        "title": "Priya Shah - LinkedIn", "snippet": snippet,
        "link": "https://linkedin.com/in/priya-shah",
    })
    ws = await workspace_factory("owner", with_deal=True)

    response = await async_client.post(
        f"/v1/deals/{ws.deal_ids[0]}/committee/auto-find",
        headers=ws.headers,
        json={"role_tag": "Budget Owner", "company_name": "Apex Logistics"},
    )
    assert response.status_code == 200
    candidate = response.json()
    if found:
        assert candidate["name"] == "Priya Shah" and candidate["email"] is None
    else:
        assert candidate is None


@pytest.mark.asyncio
async def test_stream_committee_discovery(async_client, workspace_factory):
    """The real-time SSE stream emits all four discovery milestones."""
    ws = await workspace_factory("owner", with_deal=True)

    response = await async_client.get(
        f"/v1/deals/{ws.deal_ids[0]}/committee/stream"
        "?role_tag=Budget+Owner&company_name=Apex+Logistics+Global&domain=apexlogistics.com",
        headers=ws.headers,
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get("content-type", "")
    content = response.text
    assert "gap_detected" in content
    assert "searching_registry" in content
    assert "waterfall_verification" in content
    assert "discovery_complete" in content


@pytest.mark.asyncio
async def test_stream_rejects_foreign_deal(async_client, workspace_factory):
    """The ownership check must happen before the stream opens, not inside the generator."""
    victim = await workspace_factory("victim", with_deal=True)
    attacker = await workspace_factory("attacker")

    response = await async_client.get(
        f"/v1/deals/{victim.deal_ids[0]}/committee/stream?role_tag=Budget+Owner",
        headers=attacker.headers,
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_discovery_survives_production_log_level(async_client, workspace_factory, caplog):
    """Regression: the service logged with structlog-style kwargs through a stdlib logger.
    pytest's default level skips logger.info() before it reaches the formatting step, so the
    tests above passed while every real request (INFO enabled) crashed mid-stream."""
    caplog.set_level(logging.INFO)
    ws = await workspace_factory("loglevel", with_deal=True)

    stream = await async_client.get(
        f"/v1/deals/{ws.deal_ids[0]}/committee/stream"
        "?role_tag=Budget+Owner&company_name=Apex+Logistics+Global&domain=apexlogistics.com",
        headers=ws.headers,
    )
    assert "discovery_complete" in stream.text

    direct = await async_client.post(
        f"/v1/deals/{ws.deal_ids[0]}/committee/auto-find",
        headers=ws.headers,
        json={"role_tag": "Security Reviewer", "company_name": "Apex Logistics Global", "domain": "apexlogistics.com"},
    )
    assert direct.status_code == 200
