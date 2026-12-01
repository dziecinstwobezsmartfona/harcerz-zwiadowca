"""HTTP API for the Harcerz panel in the DBS admin and for downstream agents (articles, social posts).

    uv run harcerz-api                       # locally, on PORT (default 8000)

A thin layer over PostgresApiStore: the rules (DECISIONS, manual statuses, verdicts) live in accounts.py and
stats.py, shared with the agent and scripts/accounts.py. It never imports agent code (tests/test_stats.py),
so it runs in a small container with only the `api` dependency group (deployed on Railway).

Auth: `Authorization: Bearer <token>`, one token per client in HARCERZ_API_TOKENS ("client:scope:token,...",
scope ro = GET only, rw = also writes). `X-Actor` (e.g. the editor's email) is only logged.
"""

import base64
import binascii
import hmac
import json
import logging
import os
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import config, platforms
from .accounts import PendingProposalError, proposal_outcome
from .api_schemas import (
    Account,
    AccountConflict,
    AccountDetail,
    AccountEdit,
    AccountPage,
    AccountSource,
    AccountStatus,
    BulkReview,
    BulkReviewResult,
    Conflict,
    Decision,
    Digest,
    DigestPage,
    Health,
    Item,
    ItemPage,
    ItemReview,
    NewAccount,
    Proposal,
    ProposalConflict,
    ProposalKind,
    ProposalPage,
    ReviewStatus,
    Summary,
)
from .api_store import Page, PostgresApiStore, group_items_by_story

log = logging.getLogger("harcerz_socjalny.api")

SCOPES = ("ro", "rw")
MAX_ACTOR = 200


@dataclass(frozen=True)
class Client:
    name: str
    scope: Literal["ro", "rw"]


def parse_tokens(raw: str) -> dict[str, Client]:
    """'client:scope:token,...' -> {token: Client}. Raises ValueError on a malformed entry."""
    tokens: dict[str, Client] = {}
    for entry in filter(None, (e.strip() for e in raw.split(","))):
        parts = entry.split(":", 2)
        if len(parts) != 3 or not all(parts) or parts[1] not in SCOPES:
            raise ValueError(f"HARCERZ_API_TOKENS: expected client:ro|rw:token, got {parts[0]!r}...")
        name, scope, token = parts
        if len(token) < 16:
            raise ValueError(f"HARCERZ_API_TOKENS: token for {name!r} is too short (min 16 characters)")
        if token in tokens:
            raise ValueError(f"HARCERZ_API_TOKENS: duplicate token for {name!r}")
        tokens[token] = Client(name, scope)
    return tokens


# ---------------------------------------------------------------- cursors


def encode_cursor(key: Any) -> str | None:
    if key is None:
        return None
    if isinstance(key, date | datetime):
        key = key.isoformat()
    return base64.urlsafe_b64encode(json.dumps(key, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None, parse: Callable[[Any], Any]) -> Any:
    """Opaque cursor -> the store's key. A cursor that doesn't decode is the client's error (422)."""
    if not cursor:
        return None
    try:
        return parse(json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))))
    except (binascii.Error, ValueError, TypeError, KeyError, IndexError) as e:
        raise HTTPException(422, "invalid cursor") from e


def _int_key(value: Any) -> int:
    if not isinstance(value, int):
        raise TypeError("cursor key must be an int")
    return value


def _reviewed_key(value: Any) -> tuple[str, int]:
    at, item_id = value
    datetime.fromisoformat(at)
    return at, _int_key(item_id)


# ---------------------------------------------------------------- dependencies

bearer = HTTPBearer(auto_error=False, description="One token per client (HARCERZ_API_TOKENS)")


def get_store(request: Request) -> PostgresApiStore:
    return request.app.state.store


def authenticate(request: Request, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Client:
    tokens: dict[str, Client] = request.app.state.tokens or {}
    if creds is None:
        raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    given = creds.credentials.encode()
    client = None
    for token, c in tokens.items():  # compare against every token, in constant time
        if hmac.compare_digest(given, token.encode()):
            client = c
    if client is None:
        raise HTTPException(401, "unknown token", headers={"WWW-Authenticate": "Bearer"})
    request.state.client = client
    return client


def require_write(client: Annotated[Client, Depends(authenticate)]) -> Client:
    if client.scope != "rw":
        raise HTTPException(403, "this token is read-only")
    return client


Store = Annotated[PostgresApiStore, Depends(get_store)]
Limit = Annotated[int, Query(ge=1, le=200)]


# ---------------------------------------------------------------- response shaping


def _counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"pending": 0, "selected": 0, "rejected": 0}
    for it in items:
        counts[it["review_status"]] += 1
    return counts


def digest_out(digest: dict[str, Any]) -> dict[str, Any]:
    items = digest.pop("items")
    return {**digest, "stories": group_items_by_story(digest.get("stories") or [], items), "counts": _counts(items)}


def proposal_out(row: dict[str, Any]) -> dict[str, Any]:
    account = {"id": row["account_id"], "platform": row["account_platform"], "url": row["account_url"],
               "name": row["account_name"], "status": row["account_status"]}
    fields = ("id", "kind", "reason", "evidence", "status", "created_at", "decided_at")
    return {**{k: row[k] for k in fields}, "account": account, "outcome": proposal_outcome(row["kind"])}


def page_out(page: Page, shape: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"data": [shape(r) for r in page.rows] if shape else page.rows, "next_cursor": encode_cursor(page.next_key)}


# ---------------------------------------------------------------- routes

v1 = APIRouter(prefix="/v1", dependencies=[Depends(authenticate)])


@v1.get("/summary", response_model=Summary, summary="Counts for the panel's overview and nav badge")
def summary(store: Store):
    return store.summary()


@v1.get("/digests", response_model=DigestPage, summary="Digests, newest first, with verdict counts")
def list_digests(store: Store, limit: Limit = 50, cursor: str | None = None):
    before = decode_cursor(cursor, date.fromisoformat)
    page = store.list_digests(limit=limit, before=before)
    return page_out(page, lambda r: {**r, "counts": {k: r[k] for k in ("pending", "selected", "rejected")}})


@v1.get("/digests/by-date/{digest_date}", response_model=Digest, summary="One digest by its date")
def get_digest_by_date(digest_date: date, store: Store):
    digest = store.get_digest(digest_date=digest_date)
    if digest is None:
        raise HTTPException(404, "no digest for this date")
    return digest_out(digest)


@v1.get("/digests/{digest_id}", response_model=Digest, summary="One digest with its items grouped by story")
def get_digest(digest_id: int, store: Store):
    digest = store.get_digest(digest_id=digest_id)
    if digest is None:
        raise HTTPException(404, "no such digest")
    return digest_out(digest)


@v1.get("/items", response_model=ItemPage, summary="Digest items across digests (the downstream agents' queue)")
def list_items(
    store: Store,
    review_status: ReviewStatus | None = None,
    digest_id: int | None = None,
    account_id: int | None = None,
    category: str | None = None,
    min_relevance: Annotated[int | None, Query(ge=0, le=10)] = None,
    since: Annotated[date | None, Query(description="Digest date from (inclusive)")] = None,
    until: Annotated[date | None, Query(description="Digest date to (inclusive)")] = None,
    reviewed_since: Annotated[
        datetime | None, Query(description="Verdicts given at or after this time; orders by verdict time, oldest first")
    ] = None,
    limit: Limit = 50,
    cursor: str | None = None,
):
    after = decode_cursor(cursor, _reviewed_key if reviewed_since is not None else _int_key)
    page = store.list_items(
        review_status=review_status, digest_id=digest_id, account_id=account_id, category=category,
        min_relevance=min_relevance, since=since, until=until, reviewed_since=reviewed_since, after=after, limit=limit,
    )
    return page_out(page)


@v1.get("/accounts", response_model=AccountPage, summary="Accounts with their stats over the review window")
def list_accounts(
    store: Store,
    status: AccountStatus | None = None,
    platform: str | None = None,
    source: AccountSource | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
):
    page = store.find_accounts(status=status, platform=platform, source=source, after=decode_cursor(cursor, _int_key), limit=limit)
    return page_out(page)


@v1.get("/accounts/{account_id}", response_model=AccountDetail, summary="One account with checks, items and proposals")
def get_account(account_id: int, store: Store):
    account = store.get_account(account_id)
    if account is None:
        raise HTTPException(404, "no such account")
    return {**account, "proposals": [proposal_out(p) for p in account["proposals"]]}


@v1.get("/proposals", response_model=ProposalPage, summary="Proposals to add or remove accounts, oldest first")
def list_proposals(
    store: Store,
    status: Literal["pending", "accepted", "dismissed", "all"] = "pending",
    kind: ProposalKind | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
):
    page = store.find_proposals(
        status=None if status == "all" else status, kind=kind, after=decode_cursor(cursor, _int_key), limit=limit
    )
    return page_out(page, proposal_out)


# ---------------------------------------------------------------- writes (rw tokens only)

w1 = APIRouter(prefix="/v1", dependencies=[Depends(require_write)], responses={403: {"description": "Read-only token"}})


@w1.patch("/items/{item_id}", response_model=Item, summary="Set the verdict on one item",
          responses={404: {"description": "No such item (its digest may have been replaced: reload it)"}})
def review_item(item_id: int, body: ItemReview, store: Store):
    if not store.set_review_status([item_id], body.review_status):
        raise HTTPException(404, "no such item; reload the digest")
    return store.get_items([item_id])[0]


@w1.post("/items/review", response_model=BulkReviewResult, summary="Set the verdict on many items at once")
def review_items(body: BulkReview, store: Store):
    ids = sorted(set(body.ids))
    updated = store.set_review_status(ids, body.review_status)
    return {"updated": updated, "missing": sorted(set(ids) - set(updated))}


@w1.post("/proposals/{proposal_id}/decision", response_model=Proposal, summary="Accept or dismiss a pending proposal",
         responses={404: {"description": "No such proposal"}, 409: {"model": Conflict, "description": "Already decided"}})
def decide_proposal(proposal_id: int, body: Decision, store: Store):
    if store.decide(proposal_id, body.accept) is None:
        existing = store.get_proposal(proposal_id)
        if existing is None:
            raise HTTPException(404, "no such proposal")
        raise HTTPException(409, f"proposal already {existing['status']}")
    return proposal_out(store.get_proposal(proposal_id))


@w1.post("/accounts", response_model=Account, status_code=201, summary="Add an account by hand (active, source manual)",
         responses={409: {"model": AccountConflict, "description": "The account already exists (restore it with PATCH)"}})
def add_account(body: NewAccount, store: Store):
    try:
        platform = body.platform or getattr(platforms.for_link(body.url), "name", None)
        if platform is None:
            raise ValueError(f"can't tell the platform of {body.url!r}: send platform")
        account_id, inserted = store.add_account(platform, body.url, name=body.name or None, note=body.note or None)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    account = store.find_account(account_id)
    if not inserted:
        conflict = AccountConflict(detail="account already exists", account=account)
        return JSONResponse(conflict.model_dump(mode="json"), status_code=409)
    return account


@w1.patch("/accounts/{account_id}", response_model=Account, summary="Change an account's status, name or note",
          responses={404: {"description": "No such account"},
                     409: {"model": ProposalConflict, "description": "A pending proposal decides the status"}})
def edit_account(account_id: int, body: AccountEdit, store: Store):
    try:
        updated = store.update_account(account_id, status=body.status, name=body.name, note=body.note)
    except PendingProposalError as e:
        conflict = ProposalConflict(detail="decide the pending proposal instead", proposal={"id": e.proposal_id, "kind": e.kind})
        return JSONResponse(conflict.model_dump(mode="json"), status_code=409)
    if updated is None:
        raise HTTPException(404, "no such account")
    return store.find_account(account_id)


# ---------------------------------------------------------------- the app


def create_app(store: PostgresApiStore | None = None, tokens: dict[str, Client] | None = None) -> FastAPI:
    """Without `store`, the app opens a connection pool on HARCERZ_API_DB_URL (default SUPABASE_DB_URL) at startup;
    without `tokens`, it reads HARCERZ_API_TOKENS. Both are checked at startup, not at import, so importing this
    module needs no config."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = None
        if app.state.tokens is None:
            app.state.tokens = parse_tokens(config.HARCERZ_API_TOKENS)
        if not app.state.tokens:
            raise RuntimeError("HARCERZ_API_TOKENS is empty: refusing to start an open API")
        if app.state.store is None:
            if not config.HARCERZ_API_DB_URL:
                raise RuntimeError("neither HARCERZ_API_DB_URL nor SUPABASE_DB_URL is set")
            from psycopg_pool import ConnectionPool

            pool = ConnectionPool(
                config.HARCERZ_API_DB_URL, min_size=1, max_size=config.HARCERZ_API_POOL_MAX, open=True,
                kwargs={"connect_timeout": 15}, check=ConnectionPool.check_connection, timeout=10, name="harcerz-api",
            )
            app.state.store = PostgresApiStore(config.HARCERZ_API_DB_URL, pool=pool)
        log.info("harcerz-api started; clients: %s", ", ".join(sorted({c.name for c in app.state.tokens.values()})))
        try:
            yield
        finally:
            if pool is not None:
                pool.close()

    app = FastAPI(
        title="harcerz-api",
        version="1",
        description="Digests, items, accounts and proposals of the harcerz-socjalny agent.",
        lifespan=lifespan,
        docs_url="/docs",  # Swagger UI ("Authorize" takes a bearer token); the schema itself needs no token
        redoc_url=None,
        openapi_url="/openapi.json",
    )
    app.state.store = store
    app.state.tokens = tokens

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        client = getattr(request.state, "client", None)
        actor = (request.headers.get("x-actor") or "")[:MAX_ACTOR]
        log.info(
            "%s %s %s %.0fms client=%s actor=%s", request.method, request.url.path, response.status_code,
            (time.perf_counter() - started) * 1000, client.name if client else "-", actor or "-",
        )
        return response

    @app.exception_handler(psycopg.OperationalError)
    async def database_unavailable(request: Request, exc: psycopg.OperationalError):
        log.error("database unavailable: %s", exc)
        return JSONResponse({"detail": "database unavailable"}, status_code=503)

    @app.get("/healthz", response_model=Health, include_in_schema=False)
    def healthz():
        return {"status": "ok", "version": os.getenv("RAILWAY_GIT_COMMIT_SHA")}

    app.include_router(v1)
    app.include_router(w1)
    return app


app = create_app()


def main() -> None:
    """Entry point `harcerz-api`: serve the app with uvicorn on PORT (Railway sets it)."""
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(
        "harcerz_socjalny.api:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")),
        proxy_headers=True, forwarded_allow_ips="*", access_log=False,
    )
