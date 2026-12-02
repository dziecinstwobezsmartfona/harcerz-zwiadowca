"""Smoke-test a running harcerz-api over HTTP against the real Supabase, then delete the test rows.

    uv run harcerz-api                                       # terminal 1
    uv run python scripts/try_api_http.py [--keep]           # terminal 2 (default --url http://localhost:8000)
    uv run python scripts/try_api_http.py --url https://<railway domain> --rw-token ... --ro-token ...

Set-up and clean-up use SUPABASE_DB_URL (the owner) directly: the same test rows as scripts/try_api.py (a paused
test account, a digest dated 2000-01-01 with three items), plus a 'remove' proposal written as the agent would.
Nothing else is touched, so it's safe to point at the deployed API.

Then, through HTTP: health and schema without a token -> auth (401, 403) -> summary -> digest by date, grouped
by story -> items with a cursor -> verdicts (PATCH, back to pending, 404, bulk with a missing id, reviewed_since)
-> accounts list and detail -> edits, blocked by the pending proposal (409) -> proposal decision (200, 409, 404)
-> manual add (201, duplicate 409, 422), immediately set to 'removed' so the agent never reads it.

Tokens: --rw-token / --ro-token, or HARCERZ_API_RW_TOKEN / HARCERZ_API_RO_TOKEN, or else the first rw and ro
client in HARCERZ_API_TOKENS (the local .env). Without a ro token the 403 check is skipped.
"""

import argparse
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
from try_api import ACCOUNT, PREFIX, TEST_DATE, cleanup, seed  # scripts/ is on sys.path when run as a script

from harcerz_zwiadowca import config
from harcerz_zwiadowca.api import parse_tokens
from harcerz_zwiadowca.api_store import PostgresApiStore

ADDED = PREFIX + "-http-added"


def expect(resp: httpx.Response, status: int) -> Any:
    if resp.status_code != status:
        raise AssertionError(f"{resp.request.method} {resp.request.url.path}: expected {status}, got {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def tokens_from_args(args: argparse.Namespace) -> tuple[str, str | None]:
    rw = args.rw_token or os.getenv("HARCERZ_API_RW_TOKEN")
    ro = args.ro_token or os.getenv("HARCERZ_API_RO_TOKEN")
    if not rw or not ro:
        clients = parse_tokens(config.HARCERZ_API_TOKENS)
        rw = rw or next((t for t, c in clients.items() if c.scope == "rw"), None)
        ro = ro or next((t for t, c in clients.items() if c.scope == "ro"), None)
    if not rw:
        raise SystemExit("no rw token: pass --rw-token, set HARCERZ_API_RW_TOKEN, or add a rw client to HARCERZ_API_TOKENS")
    return rw, ro


def all_pages(api: httpx.Client, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    rows, cursor = [], None
    while True:
        page = expect(api.get(path, params={**params, "limit": 200, **({"cursor": cursor} if cursor else {})}), 200)
        rows += page["data"]
        cursor = page["next_cursor"]
        if not cursor:
            return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000", help="the running API (default: %(default)s)")
    parser.add_argument("--rw-token")
    parser.add_argument("--ro-token")
    parser.add_argument("--keep", action="store_true", help="leave the test rows in Supabase")
    args = parser.parse_args()
    rw, ro = tokens_from_args(args)

    headers = {"X-Actor": "scripts/try_api_http.py"}
    with (
        psycopg.connect(config.SUPABASE_DB_URL, autocommit=True) as owner,
        httpx.Client(base_url=args.url, timeout=30, headers=headers) as anon,
        httpx.Client(base_url=args.url, timeout=30, headers={**headers, "Authorization": f"Bearer {rw}"}) as api,
    ):
        account_id, digest_id, item_ids = seed(owner)
        print(f"0. set-up: account {account_id} (paused), digest {digest_id} ({TEST_DATE}), items {item_ids}")
        try:
            check(anon, api, ro, account_id, digest_id, item_ids)
        finally:
            if not args.keep:
                cleanup(owner)
                print("test rows deleted")
    print("OK")


def check(anon: httpx.Client, api: httpx.Client, ro: str | None, account_id: int, digest_id: int, item_ids: list[int]) -> None:
    health = expect(anon.get("/healthz"), 200)
    expect(anon.get("/openapi.json"), 200)
    print("1. healthz:", health)

    expect(anon.get("/v1/summary"), 401)
    expect(anon.get("/v1/summary", headers={"Authorization": "Bearer not-a-real-token-0000"}), 401)
    if ro:
        ro_auth = {"Authorization": f"Bearer {ro}"}
        expect(anon.get("/v1/summary", headers=ro_auth), 200)
        expect(anon.patch(f"/v1/items/{item_ids[0]}", json={"review_status": "selected"}, headers=ro_auth), 403)
        print("2. auth: 401 without / with a bad token, ro token reads but gets 403 on a write")
    else:
        print("2. auth: 401 without / with a bad token (no ro token: 403 check skipped)")

    summary = expect(api.get("/v1/summary"), 200)
    print("3. summary:", summary["pending_items"], "pending items,", summary["pending_proposals"], "| latest:", summary["latest_digest"])
    assert summary["latest_digest"] is not None

    digest = expect(api.get(f"/v1/digests/by-date/{TEST_DATE}"), 200)
    assert digest["id"] == digest_id and digest["counts"] == {"pending": 3, "selected": 0, "rejected": 0}
    groups = [(s["title"], [it["relevance"] for it in s["items"]]) for s in digest["stories"]]
    print("4. digest", digest_id, "stories:", groups)
    assert groups == [("Historia A", [10, 9]), ("Historia B", [8])]
    assert expect(api.get(f"/v1/digests/{digest_id}"), 200) == digest
    expect(api.get("/v1/digests/-1"), 404)

    first = expect(api.get("/v1/items", params={"digest_id": digest_id, "limit": 2}), 200)
    rest = expect(api.get("/v1/items", params={"digest_id": digest_id, "limit": 2, "cursor": first["next_cursor"]}), 200)
    ids = [it["id"] for it in first["data"] + rest["data"]]
    print("5. items pages:", [it["id"] for it in first["data"]], [it["id"] for it in rest["data"]])
    assert first["next_cursor"] and rest["next_cursor"] is None and ids == sorted(item_ids, reverse=True)
    expect(api.get("/v1/items", params={"cursor": "not a cursor"}), 422)

    before = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    a, b, c = sorted(item_ids)
    item = expect(api.patch(f"/v1/items/{a}", json={"review_status": "selected"}), 200)
    assert item["review_status"] == "selected" and item["reviewed_at"]
    item = expect(api.patch(f"/v1/items/{a}", json={"review_status": "pending"}), 200)
    assert item["review_status"] == "pending" and item["reviewed_at"] is None
    expect(api.patch("/v1/items/-1", json={"review_status": "selected"}), 404)
    expect(api.patch(f"/v1/items/{a}", json={"review_status": "maybe"}), 422)
    bulk = expect(api.post("/v1/items/review", json={"ids": [c, b, -1], "review_status": "rejected"}), 200)
    assert bulk == {"updated": [b, c], "missing": [-1]}
    polled = all_pages(api, "/v1/items", {"review_status": "rejected", "reviewed_since": before, "digest_id": digest_id})
    print("6. verdicts: PATCH set + cleared, bulk", bulk, "| polled", [it["id"] for it in polled])
    assert sorted(it["id"] for it in polled) == [b, c]

    accounts = all_pages(api, "/v1/accounts", {"source": "manual", "status": "paused"})
    acc = next(x for x in accounts if x["id"] == account_id)
    print("7. account stats:", acc["performance"], "| at risk:", acc["at_risk_reason"])
    assert acc["url"] == ACCOUNT and acc["performance"]["checks"] == 2 and acc["performance"]["ok_rate"] == 0.5
    detail = expect(api.get(f"/v1/accounts/{account_id}"), 200)
    assert len(detail["checks"]) == 2 and len(detail["items"]) == 3 and detail["proposals"] == []
    expect(api.get("/v1/accounts/-1"), 404)

    edited = expect(api.patch(f"/v1/accounts/{account_id}", json={"name": "Test API 2", "note": "notatka"}), 200)
    assert (edited["name"], edited["note"], edited["status"]) == ("Test API 2", "notatka", "paused")
    PostgresApiStore(config.SUPABASE_DB_URL).save_review(
        [{"account_id": account_id, "reason": "inactive", "evidence": {"test": True}}], [], []
    )
    conflict = expect(api.patch(f"/v1/accounts/{account_id}", json={"status": "removed"}), 409)
    print("8. account edits ok; status change blocked by", conflict["proposal"])
    assert conflict["proposal"]["kind"] == "remove"

    proposals = all_pages(api, "/v1/proposals", {"kind": "remove"})
    prop = next(p for p in proposals if p["account"]["id"] == account_id)
    assert prop["outcome"] == {"accept": "removed", "dismiss": None} and prop["status"] == "pending"
    decided = expect(api.post(f"/v1/proposals/{prop['id']}/decision", json={"accept": False}), 200)
    assert decided["status"] == "dismissed" and decided["account"]["status"] == "paused"
    expect(api.post(f"/v1/proposals/{prop['id']}/decision", json={"accept": True}), 409)
    expect(api.post("/v1/proposals/-1/decision", json={"accept": True}), 404)
    removed = expect(api.patch(f"/v1/accounts/{account_id}", json={"status": "removed"}), 200)
    restored = expect(api.patch(f"/v1/accounts/{account_id}", json={"status": "paused"}), 200)
    print("9. proposal", prop["id"], "dismissed (again: 409) | account", removed["status"], "->", restored["status"])

    added = expect(api.post("/v1/accounts", json={"platform": "facebook", "url": ADDED + "/", "name": "Dodane"}), 201)
    try:
        assert (added["url"], added["status"], added["source"]) == (ADDED, "active", "manual")
        dup = expect(api.post("/v1/accounts", json={"url": ADDED}), 409)
        assert dup["account"]["id"] == added["id"]
        expect(api.post("/v1/accounts", json={"platform": "instagram", "url": ADDED}), 422)
        expect(api.post("/v1/accounts", json={"url": ""}), 422)
    finally:  # an active test account must not wait for the next scheduled run
        expect(api.patch(f"/v1/accounts/{added['id']}", json={"status": "removed"}), 200)
    print("10. manual add:", added["id"], "(duplicate 409, bad input 422), then removed")


if __name__ == "__main__":
    main()
