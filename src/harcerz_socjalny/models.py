"""Schemas for structured output from a social media page"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field


class AccountRef(BaseModel):
    name: str = Field(description="The account's or page's name as shown")
    url: str | None = Field(
        None, description="Link to the account, copied exactly from a '/url:' line in the post. Null if none."
    )


class Post(BaseModel):
    url: str | None = Field(
        None,
        description="The post's own permalink, copied exactly from a '/url:' line inside that post. "
        "Null if the post has no visible permalink.",
    )
    posted_at: str | None = Field(
        None, description="Publication date as ISO 8601 (e.g. 2026-11-29 or 2026-11-29T18:20). Null if unknown."
    )
    text: str = Field(description="The full post text, verbatim, in its original language")
    shared_from: AccountRef | None = Field(
        None, description="If the post shares another account's post: that account. Null otherwise."
    )
    mentioned_accounts: list[AccountRef] = Field(
        default_factory=list,
        description="Organizations, pages and public figures mentioned or tagged in the post (not private persons)",
    )
    external_link: str | None = Field(None, description="Link to an article or website shared in the post, if any")


class ResearchPost(Post):
    """A paper from a research reader (research.py). Never an LLM schema: the reader fills it from the API."""

    author: str | None = Field(None, description="The journal, or '<server> (preprint)'; replaces the account name")


class AccountPage(BaseModel):
    blocked: bool = Field(
        False,
        description="True if the page shows a login form, captcha, security check, "
        "'content isn't available' or a similar wall instead of posts",
    )
    blocked_reason: str | None = Field(None, description="Short description of what blocked the page")
    posts: list[Post] = Field(default_factory=list)


@dataclass
class ReadResult:
    """What a reader (reader.READERS) returns for one account."""

    page: AccountPage
    stats: dict


# ---------------------------------------------------------------- triage

Category = Literal["research", "policy_law", "schools", "parents", "campaigns", "tech_industry", "other"]


class ItemAssessment(BaseModel):
    index: int = Field(description="The number of the post, from its '### Item N' header")
    relevance: int = Field(ge=0, le=10, description="0 = unrelated, 10 = must-read for the foundation today")
    category: Category = Field(description="The best-fitting topic")
    reason: str = Field(description="One short sentence in English explaining the score")


class TriageResult(BaseModel):
    assessments: list[ItemAssessment] = Field(default_factory=list, description="One assessment per post")


# ---------------------------------------------------------------- digest
# Every free-text field is written in Polish, even for posts in English.

POLISH = "In Polish."


class DigestStory(BaseModel):
    title: str = Field(description=f"Short, informative story title. {POLISH}")
    summary: str = Field(description=f"2-4 sentences: what happened and why it matters to the foundation. {POLISH}")
    category: Category = Field(description="The best-fitting topic")
    item_indices: list[int] = Field(description="Numbers N of the '### Item N' posts this story is based on")
    is_follow_up: bool = Field(False, description="True if this continues a story from the recent digests")


class DigestIdea(BaseModel):
    title: str = Field(description=f"Working title of the article or post. {POLISH}")
    format: str = Field(description="article, facebook_post, instagram_post, newsletter or other")
    angle: str = Field(description=f"1-2 sentences: what to say and which story it builds on. {POLISH}")


class DigestDraft(BaseModel):
    headline: str = Field(description=f"One-line headline of the day. {POLISH}")
    summary: str = Field(description=f"2-4 sentence overview of the day. {POLISH}")
    stories: list[DigestStory] = Field(default_factory=list, description="Most important first")
    ideas: list[DigestIdea] = Field(default_factory=list, description="1-3 ideas for the foundation's own content")
