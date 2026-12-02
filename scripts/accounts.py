"""Manage the accounts in Supabase until the front-end does it.

    uv run python scripts/accounts.py list [--status active]
    uv run python scripts/accounts.py proposals [--all]
    uv run python scripts/accounts.py accept <proposal id>      # add: account becomes active; remove: removed
    uv run python scripts/accounts.py dismiss <proposal id>     # add: account is rejected; remove: stays active
    uv run python scripts/accounts.py add <url> [--platform facebook|web] [--name NAME] [--note NOTE]
    uv run python scripts/accounts.py status <account id> <active|paused|removed|...>
    uv run python scripts/accounts.py review <digest item id> <selected|rejected|pending>
"""

import argparse
import json

from harcerz_zwiadowca import config, platforms
from harcerz_zwiadowca.accounts import ACCOUNT_STATUSES, REVIEW_STATUSES, PostgresAccountStore


def show_proposal(p: dict) -> None:
    evidence = {k: v for k, v in p["evidence"].items() if k not in ("since", "window_days")}
    check = evidence.pop("check", None)
    print(f"[{p['id']}] {p['status']:<9} {p['kind']:<6} {p['reason']:<17} {p['url']}  {p['name'] or ''}")
    print(f"      {json.dumps(evidence, ensure_ascii=False, default=str)}")
    if check:
        print(f"      check: {check.get('relevant_posts')}/{check.get('posts')} relevant posts, latest {check.get('latest_post')}")
        for ex in check.get("examples", []):
            print(f"        {ex['relevance']}/10 {ex['url']}  {ex['excerpt'][:100]}")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("--status", choices=ACCOUNT_STATUSES)
    p = sub.add_parser("proposals")
    p.add_argument("--all", action="store_true", help="also decided proposals")
    for name in ("accept", "dismiss"):
        sub.add_parser(name).add_argument("proposal_id", type=int)
    p = sub.add_parser("add")
    p.add_argument("url")
    p.add_argument("--platform", choices=platforms.names(), help="default: the platform the URL belongs to")
    p.add_argument("--name")
    p.add_argument("--note")
    p = sub.add_parser("status")
    p.add_argument("account_id", type=int)
    p.add_argument("status", choices=ACCOUNT_STATUSES)
    p = sub.add_parser("review")
    p.add_argument("item_id", type=int)
    p.add_argument("verdict", choices=REVIEW_STATUSES)
    args = parser.parse_args()

    store = PostgresAccountStore(config.SUPABASE_DB_URL)
    if args.cmd == "list":
        for acc in store.list_accounts(args.status):
            print(f"[{acc['id']}] {acc['status']:<12} {acc['source']:<10} {acc['platform']:<9} {acc['url']}  {acc['name'] or ''}")
    elif args.cmd == "proposals":
        for prop in store.proposals(None if args.all else "pending"):
            show_proposal(prop)
    elif args.cmd in ("accept", "dismiss"):
        result = store.decide(args.proposal_id, accept=args.cmd == "accept")
        if result is None:
            print("No pending proposal with this id.")
        else:
            print(f"Proposal {args.proposal_id} {result['status']}; account status: {result['account_status'] or 'unchanged'}")
    elif args.cmd == "add":
        platform = args.platform or getattr(platforms.for_link(args.url), "name", None)
        if platform is None:
            parser.error(f"can't tell the platform of {args.url!r}: pass --platform")
        acc_id, is_new = store.add_account(platform, args.url, name=args.name, note=args.note)
        print(f"Account {acc_id} ({platform}) {'added' if is_new else 'already exists'}.")
    elif args.cmd == "status":
        print("Updated." if store.set_status(args.account_id, args.status) else "No such account.")
    elif args.cmd == "review":
        # A stand-in for the front-end: record a reader's verdict on a digest item
        print("Updated." if store.set_review_status([args.item_id], args.verdict) else "No such digest item.")


if __name__ == "__main__":
    main()
