"""The inline prep path (no Temporal) used to 500: it called route handlers without the tenant."""
import pytest

from app.api.v1 import meetings


@pytest.mark.asyncio
async def test_prep_inline_without_temporal(async_client, workspace_factory, monkeypatch):
    async def no_temporal():
        return None

    monkeypatch.setattr(meetings, "get_temporal_client", no_temporal)
    ws = await workspace_factory("prep")
    created = await async_client.post(
        "/v1/meetings", headers=ws.headers, json={"title": "Demo", "company_name": "Acme"}
    )
    resp = await async_client.post(f"/v1/meetings/{created.json()['id']}/prep", headers=ws.headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"
