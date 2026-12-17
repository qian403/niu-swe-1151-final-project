"""成本估算與 token 配額判斷。"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import cost_service
from app.services.cost_service import (
    DEFAULT_COST_PER_1K,
    check_quota,
    estimate_cost,
    estimate_usage_cost,
    quota_status,
)


def test_estimate_cost_uses_output_rate_for_chat():
    assert estimate_cost(1000, "gpt-4o-mini", "chat", DEFAULT_COST_PER_1K) == 0.0006


def test_estimate_cost_uses_input_rate_for_embedding():
    assert estimate_cost(2000, "gpt-4o", "embed", DEFAULT_COST_PER_1K) == 0.005


def test_estimate_cost_matches_provider_prefixed_model_and_flat_rate():
    assert estimate_cost(1000, "openai/gpt-4o-mini", "chat", DEFAULT_COST_PER_1K) == 0.0006
    assert estimate_cost(500, "custom", "chat", {"custom": 0.002}) == 0.001


def test_estimate_cost_unknown_model_is_free_and_zero_tokens_cost_nothing():
    assert estimate_cost(1000, "no-such-model", "chat", DEFAULT_COST_PER_1K) == 0.0
    assert estimate_cost(0, "gpt-4o", "chat", DEFAULT_COST_PER_1K) == 0.0


def test_estimate_usage_cost_splits_input_and_output():
    cost, snapshot = estimate_usage_cost(1000, 1000, "gpt-4o", "chat", DEFAULT_COST_PER_1K)

    assert cost == 0.0125
    assert snapshot == {"input": 0.0025, "output": 0.01}


def test_estimate_usage_cost_ignores_output_tokens_for_embedding():
    cost, _ = estimate_usage_cost(
        1000, 9999, "text-embedding-3-small", "embedding", DEFAULT_COST_PER_1K
    )

    assert cost == 0.00002


@pytest.mark.parametrize(
    ("used", "expected_percent", "expected_status"),
    [(0, 0, "ok"), (799, 79, "ok"), (800, 80, "warning"), (1000, 100, "exceeded")],
)
async def test_quota_status_thresholds(monkeypatch, used, expected_percent, expected_status):
    async def fake_usage(db, user_id):
        return used

    monkeypatch.setattr(cost_service, "monthly_usage", fake_usage)

    result = await quota_status(None, SimpleNamespace(id="u", token_quota=1000))

    assert result["quota_percent"] == expected_percent
    assert result["quota_status"] == expected_status


async def test_quota_status_with_zero_quota_is_exceeded(monkeypatch):
    async def fake_usage(db, user_id):
        return 0

    monkeypatch.setattr(cost_service, "monthly_usage", fake_usage)

    result = await quota_status(None, SimpleNamespace(id="u", token_quota=0))

    assert result["quota_status"] == "exceeded"


async def test_check_quota_skips_without_db_or_user():
    await check_quota(None, "u")
    await check_quota(object(), None)


# TC-R28 / AI-RSK-003：額度用完 429
async def test_check_quota_raises_429_when_used_up(client, register):
    from sqlalchemy import update

    from app.models.database import SessionLocal
    from app.models.tables import TokenUsage, User

    alice = await register("alice")
    async with SessionLocal() as db:
        await db.execute(update(User).where(User.id == alice["id"]).values(token_quota=100))
        db.add(
            TokenUsage(user_id=alice["id"], feature="chat", model="gpt-4o-mini", tokens_used=100)
        )
        await db.commit()

        with pytest.raises(HTTPException) as exc:
            await check_quota(db, alice["id"])

    assert exc.value.status_code == 429
    assert exc.value.detail["code"] == "quota_exceeded"
