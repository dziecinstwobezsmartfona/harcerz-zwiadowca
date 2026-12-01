"""The /v1 contract of the HTTP API: request and response models.

Changes stay additive within /v1 (new optional fields or endpoints); clients ignore fields they don't know.
Renaming or removing a field means /v2.
"""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .accounts import ACCOUNT_PLATFORMS, ACCOUNT_SOURCES, ACCOUNT_STATUSES, MANUAL_STATUSES, REVIEW_STATUSES

ReviewStatus = Literal[REVIEW_STATUSES]
AccountStatus = Literal[ACCOUNT_STATUSES]
ManualStatus = Literal[MANUAL_STATUSES]
AccountSource = Literal[ACCOUNT_SOURCES]
Platform = Literal[ACCOUNT_PLATFORMS]
ProposalKind = Literal["add", "remove"]
ProposalStatus = Literal["pending", "accepted", "dismissed"]


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    version: str | None = Field(None, description="Deployed git commit (RAILWAY_GIT_COMMIT_SHA)")


# ---------------------------------------------------------------- items and digests


class Item(BaseModel):
    """A post in a digest, with the reader's verdict."""

    id: int
    digest_id: int
    digest_date: date
    account_id: int | None
    account_name: str | None
    platform: str
    author: str | None
    url: str
    posted_at: datetime | None
    excerpt: str | None = Field(description="Short excerpt in the post's original language")
    category: str | None
    relevance: int | None = Field(description="0-10; only posts >= HARCERZ_MIN_RELEVANCE reach a digest")
    story_title: str | None
    review_status: ReviewStatus
    reviewed_at: datetime | None = Field(description="When the verdict was given; null while pending")


class ItemPage(BaseModel):
    data: list[Item]
    next_cursor: str | None


class ReviewCounts(BaseModel):
    pending: int
    selected: int
    rejected: int


class DigestSummary(BaseModel):
    id: int
    digest_date: date
    headline: str | None
    counts: ReviewCounts
    stats: dict[str, Any]
    langsmith_trace_url: str | None


class DigestPage(BaseModel):
    data: list[DigestSummary]
    next_cursor: str | None


class Story(BaseModel):
    """A story of the digest with its items. The last group has title null: items that match no story."""

    title: str | None
    summary: str | None = None
    category: str | None = None
    is_follow_up: bool = False
    items: list[Item]


class Digest(BaseModel):
    id: int
    digest_date: date
    headline: str | None
    summary: str | None
    stories: list[Story]
    ideas: list[dict[str, Any]] = Field(description="Article / social post ideas: title, format, angle")
    stats: dict[str, Any]
    langsmith_trace_url: str | None
    counts: ReviewCounts
    created_at: datetime
    updated_at: datetime


class LatestDigest(BaseModel):
    id: int
    digest_date: date
    headline: str | None
    langsmith_trace_url: str | None


class PendingProposals(BaseModel):
    add: int
    remove: int


class Summary(BaseModel):
    pending_items: int = Field(description="Pending items in digests from the review window")
    review_window_days: int = Field(description="Length of the review window (HARCERZ_REVIEW_WINDOW_DAYS)")
    pending_since: date = Field(description="First digest date counted in pending_items (GET /v1/items?since=...)")
    pending_proposals: PendingProposals
    latest_digest: LatestDigest | None


# ---------------------------------------------------------------- accounts and proposals


class Performance(BaseModel):
    """The account over the review window (HARCERZ_REVIEW_WINDOW_DAYS), as the account review sees it."""

    checks: int
    ok_checks: int
    ok_rate: float | None
    failed_in_a_row: int
    new_posts: int
    relevant_posts: int
    digest_items: int
    selected: int
    rejected: int
    last_checked_at: datetime | None


class PendingProposalRef(BaseModel):
    id: int
    kind: ProposalKind


class Account(BaseModel):
    id: int
    platform: str
    url: str
    name: str | None
    note: str | None
    status: AccountStatus
    source: AccountSource
    discovery: dict[str, Any] | None = Field(description="How a discovered account was found and checked")
    added_at: datetime
    status_changed_at: datetime
    performance: Performance
    at_risk_reason: str | None = Field(description="What the next clean-up would propose for an active account")
    pending_proposal: PendingProposalRef | None


class AccountPage(BaseModel):
    data: list[Account]
    next_cursor: str | None


class AccountCheck(BaseModel):
    checked_at: datetime
    status: Literal["ok", "blocked", "error"]
    new_posts: int
    relevant_posts: int
    digest_items: int


class ProposalAccount(BaseModel):
    id: int
    platform: str
    url: str
    name: str | None
    status: AccountStatus


class Outcome(BaseModel):
    """The account status after accepting or dismissing (null: unchanged)."""

    accept: AccountStatus | None
    dismiss: AccountStatus | None


class Proposal(BaseModel):
    id: int
    kind: ProposalKind
    reason: str = Field(description="discovered | failing | inactive | no_relevant_posts | not_selected")
    evidence: dict[str, Any]
    status: ProposalStatus
    created_at: datetime
    decided_at: datetime | None
    account: ProposalAccount
    outcome: Outcome


class ProposalPage(BaseModel):
    data: list[Proposal]
    next_cursor: str | None


class AccountDetail(Account):
    checks: list[AccountCheck] = Field(description="Checks in the review window, newest first")
    items: list[Item] = Field(description="The account's latest digest items")
    proposals: list[Proposal] = Field(description="All proposals for the account, newest first")


# ---------------------------------------------------------------- writes (rw tokens only)


class ItemReview(BaseModel):
    review_status: ReviewStatus = Field(description="pending clears reviewed_at; repeating a verdict keeps it")


class BulkReview(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    review_status: ReviewStatus


class BulkReviewResult(BaseModel):
    """Items that no longer exist (a digest replaced the same day re-creates its pending items) are in `missing`."""

    updated: list[int]
    missing: list[int]


class Decision(BaseModel):
    accept: bool


class NewAccount(BaseModel):
    platform: Platform | None = Field(
        None, description="Leave out to take it from the URL: facebook.com -> facebook, any other website -> web"
    )
    url: str = Field(
        min_length=1, max_length=500, description="Stored as the account's own URL (facebook.com/<name>/posts/1 -> facebook.com/<name>)"
    )
    name: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=2000)


class AccountEdit(BaseModel):
    """Omitted fields stay as they are; "" clears name or note. Removing an account is status "removed"."""

    status: ManualStatus | None = None
    name: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=2000)


class Conflict(BaseModel):
    detail: str


class AccountConflict(Conflict):
    account: Account


class ProposalConflict(Conflict):
    proposal: PendingProposalRef
