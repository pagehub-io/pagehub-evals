"""Requests — HTTP request templates with {{VAR}} substitution.

Authoring is operator-only. URL/headers/body all support {{VAR}}
placeholders that the run engine fills in from the bound environment.
Per-request ``capture`` rules feed JSONPath-lite extracts from each
response into the run-local substitution map for downstream requests.
"""

import json
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException

from api.dependencies import AuthContext, require_user
from api.requests.schemas import (
    CreateRequestRequest,
    RequestListResponse,
    RequestResponse,
)
from api.shared.events import record_event

router = APIRouter(prefix="/v1/requests")


def _row_to_response(row) -> RequestResponse:
    headers = row["headers"] or {}
    if isinstance(headers, str):
        headers = json.loads(headers)
    body = row["body"]
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            pass
    capture_raw = row["capture"] if "capture" in row.keys() else {}
    if capture_raw is None:
        capture_raw = {}
    if isinstance(capture_raw, str):
        capture_raw = json.loads(capture_raw)
    poll_raw = row["poll_until"] if "poll_until" in row.keys() else None
    if isinstance(poll_raw, str):
        poll_raw = json.loads(poll_raw)
    return RequestResponse(
        id=row["id"],
        name=row["name"],
        method=row["method"],
        url=row["url"],
        headers=headers,
        body=body,
        capture=capture_raw,
        timeout_ms=row["timeout_ms"],
        poll_until=poll_raw,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.post("", response_model=RequestResponse, status_code=201)
async def create_request(
    body: CreateRequestRequest,
    auth: AuthContext = Depends(require_user),
) -> RequestResponse:
    try:
        row = await auth.db.fetchrow(
            """
            INSERT INTO requests (owner_user_id, name, method, url, headers, body, capture, timeout_ms, poll_until)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7::jsonb, $8, $9::jsonb)
            RETURNING id, name, method, url, headers, body, capture, timeout_ms, poll_until, created_at, updated_at
            """,
            auth.actor_id,
            body.name,
            body.method,
            body.url,
            json.dumps(body.headers),
            json.dumps(body.body) if body.body is not None else None,
            json.dumps(body.capture),
            body.timeout_ms,
            json.dumps(body.poll_until.model_dump(mode="json", exclude_none=True))
            if body.poll_until is not None
            else None,
        )
    except asyncpg.UniqueViolationError as e:
        raise HTTPException(
            status_code=409,
            detail=f"A request named '{body.name}' already exists",
        ) from e
    await record_event(
        auth.db,
        actor_kind=auth.actor_kind,
        actor_id=auth.actor_id,
        kind="request.created",
        target_kind="request",
        target_id=row["id"],
        payload={"name": row["name"]},
    )
    return _row_to_response(row)


@router.get("", response_model=RequestListResponse)
async def list_requests(
    auth: AuthContext = Depends(require_user),
) -> RequestListResponse:
    rows = await auth.db.fetch(
        """
        SELECT id, name, method, url, headers, body, capture, timeout_ms, poll_until, created_at, updated_at
        FROM requests
        ORDER BY created_at DESC
        LIMIT 500
        """
    )
    return RequestListResponse(items=[_row_to_response(r) for r in rows])


@router.get("/{request_id}", response_model=RequestResponse)
async def get_request(
    request_id: UUID,
    auth: AuthContext = Depends(require_user),
) -> RequestResponse:
    row = await auth.db.fetchrow(
        """
        SELECT id, name, method, url, headers, body, capture, timeout_ms, poll_until, created_at, updated_at
        FROM requests
        WHERE id = $1
        """,
        request_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    return _row_to_response(row)
