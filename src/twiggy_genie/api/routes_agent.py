from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from twiggy_genie.agent.executor import AgentService
from twiggy_genie.agent.models import AdvanceOrderIn, ApprovalIn, CartQuantityIn, ChatMessageIn
from twiggy_genie.api.deps import get_current_profile
from twiggy_genie.commerce.profile import EvalProfile

router = APIRouter(prefix="/api/genie", tags=["genie"])


def get_agent_service(request: Request) -> AgentService:
    service = getattr(request.app.state, "agent_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Genie agent is not configured")
    return service


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Conversation not found")


def _sse(event_type: str, data: dict) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/profile")
async def genie_profile(
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    return {
        "user_id": str(profile.user_id),
        "diet": profile.diet.value,
        "allergens": list(profile.allergens),
        "city": profile.city.value,
        "address": profile.address,
        "budget": profile.budget,
        "provider": service.config.llm_provider,
        "model": service.config.llm_model,
        "high_value_threshold": service.config.high_value_threshold,
    }


@router.post("/sessions")
async def create_session(
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    state = service.create_session(str(profile.user_id))
    return {"session_id": state.session_id}


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    try:
        return await service.get_state(
            session_id,
            str(profile.user_id),
            _token_from_request(request),
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc


@router.post("/sessions/{session_id}/messages")
async def send_message(
    session_id: str,
    payload: ChatMessageIn,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> StreamingResponse:
    token = _token_from_request(request)
    try:
        job = await service.start_turn(
            session_id,
            str(profile.user_id),
            payload.message,
            payload.message_id,
            token,
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc

    async def event_stream() -> AsyncIterator[str]:
        async for event in job.stream():
            yield _sse(event.get("type", "message"), event.get("data", {}))

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/sessions/{session_id}/approve")
async def approve_order(
    session_id: str,
    payload: ApprovalIn,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    try:
        return await service.approve(
            session_id,
            str(profile.user_id),
            payload.action_id,
            payload.kind,
            _token_from_request(request),
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc


@router.patch("/sessions/{session_id}/cart/items/{item_id}")
async def update_cart_item(
    session_id: str,
    item_id: str,
    payload: CartQuantityIn,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    try:
        return await service.update_cart_item(
            session_id,
            str(profile.user_id),
            item_id,
            payload.quantity,
            _token_from_request(request),
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc


@router.delete("/sessions/{session_id}/cart/items/{item_id}")
async def delete_cart_item(
    session_id: str,
    item_id: str,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    try:
        return await service.remove_cart_item(
            session_id,
            str(profile.user_id),
            item_id,
            _token_from_request(request),
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc


@router.get("/sessions/{session_id}/orders/{order_id}")
async def track_order(
    session_id: str,
    order_id: str,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    try:
        return await service.track_order(
            session_id,
            str(profile.user_id),
            order_id,
            _token_from_request(request),
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc


@router.post("/sessions/{session_id}/orders/{order_id}/advance")
async def advance_order(
    session_id: str,
    order_id: str,
    payload: AdvanceOrderIn,
    request: Request,
    profile: EvalProfile = Depends(get_current_profile),
    service: AgentService = Depends(get_agent_service),
) -> dict:
    try:
        return await service.advance_order(
            session_id,
            str(profile.user_id),
            order_id,
            payload.status,
            _token_from_request(request),
            profile,
        )
    except KeyError as exc:
        raise _not_found() from exc


def _token_from_request(request: Request | None = None) -> str:
    # FastAPI dependency injection passes Request to endpoints; this helper keeps
    # token extraction in one place for service calls.
    if request is None:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return header.split(" ", 1)[1].strip()
