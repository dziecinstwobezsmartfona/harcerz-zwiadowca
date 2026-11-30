"""Schemas for structured output from a social media page"""

from pydantic import BaseModel, Field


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
    mentioned_accounts: list[str] = Field(
        default_factory=list, description="Accounts or pages mentioned or tagged in the post"
    )
    external_link: str | None = Field(None, description="Link to an article or website shared in the post, if any")


class AccountPage(BaseModel):
    blocked: bool = Field(
        False,
        description="True if the page shows a login form, captcha, security check, "
        "'content isn't available' or a similar wall instead of posts",
    )
    blocked_reason: str | None = Field(None, description="Short description of what blocked the page")
    posts: list[Post] = Field(default_factory=list)
