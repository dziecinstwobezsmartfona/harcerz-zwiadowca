def main() -> None:
    """CLI: run the daily pipeline once, or the account review.

    uv run harcerz-socjalny [--limit N]
    uv run harcerz-socjalny --review-accounts [--no-cleanup] [--no-discovery] [--max-candidates N] [--dry-run]
    """
    import argparse
    import json
    import logging

    parser = argparse.ArgumentParser(prog="harcerz-socjalny", description="Run the daily digest pipeline once")
    parser.add_argument("--limit", type=int, default=None, help="max accounts to read (default: HARCERZ_MAX_ACCOUNTS)")
    review = parser.add_argument_group("account review (instead of the daily run)")
    review.add_argument("--review-accounts", action="store_true",
                        help="propose accounts to remove and discover new ones (proposals go to Supabase)")
    review.add_argument("--no-cleanup", action="store_true", help="skip the removal proposals")
    review.add_argument("--no-discovery", action="store_true", help="skip the discovery of new accounts")
    review.add_argument("--max-candidates", type=int, default=None,
                        help="max discovered accounts to check in the browser (default: HARCERZ_DISCOVERY_MAX_CANDIDATES)")
    review.add_argument("--dry-run", action="store_true", help="print the proposals without saving them")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # imported here so `import harcerz_socjalny` stays light
    if args.review_accounts:
        from .review import run_review

        stats = run_review(
            cleanup=not args.no_cleanup,
            discovery=not args.no_discovery,
            dry_run=args.dry_run,
            max_candidates=args.max_candidates,
        )
    else:
        from .pipeline import run_daily

        stats = run_daily(limit=args.limit)
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
