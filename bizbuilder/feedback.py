"""Forward reviewed feedback to the Hub without sending workspace credentials."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request

from . import support

router = APIRouter()
MAX_REQUEST = 1_600_000


def _invalid_constant(value: str):
    raise ValueError(f"{value} is not JSON")


@router.post("/api/feedback")
async def feedback(request: Request):
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_REQUEST:
        raise HTTPException(413, "Feedback is too large. Retake or remove the screenshot.")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_REQUEST:
            raise HTTPException(413, "Feedback is too large. Retake or remove the screenshot.")
    try:
        payload = json.loads(raw, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Feedback must be a JSON object.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("page"), dict):
        raise HTTPException(422, "Feedback and page details are required.")
    page = support.redact({k: payload["page"].get(k) for k in ("url", "title", "viewport")})
    page["source"] = "builder"
    data = {k: payload.get(k) for k in ("message", "email", "screenshot")}
    data["page"] = page
    try:
        return await asyncio.to_thread(support._hub, "POST", "/v1/feedback", body=data, key="")
    except support.HubDown as exc:
        raise support._down(exc) from None
