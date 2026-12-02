def setup_logging(verbosity: int) -> None:
    """Log to stdout. 0: warnings and errors only; 1 (-v): + the agent's progress; 2 (-vv): + debug and libraries
    (HTTP requests, ...)."""
    import logging
    import sys

    logging.basicConfig(
        level=logging.INFO if verbosity >= 2 else logging.WARNING,
        format="%(asctime)s %(levelname)-7s %(module)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    logging.getLogger("harcerz_zwiadowca").setLevel(
        logging.DEBUG if verbosity >= 2 else logging.INFO if verbosity == 1 else logging.WARNING
    )


def main() -> None:
    """CLI: run the daily pipeline once, or the account review.

    uv run harcerz-zwiadowca [--limit N] [-v | -vv]
    uv run harcerz-zwiadowca --review-accounts [--no-cleanup] [--no-discovery] [--max-candidates N] [--dry-run] [-v | -vv]
    """
    import argparse
    import json

    parser = argparse.ArgumentParser(prog="harcerz-zwiadowca", description="Run the daily digest pipeline once")
    parser.add_argument("--limit", type=int, default=None, help="max accounts to read (default: HARCERZ_MAX_ACCOUNTS)")
    parser.add_argument("-v", "--verbose", action="count", default=0,
                        help="log progress to stdout (-vv: also debug messages and library logs such as HTTP requests)")
    review = parser.add_argument_group("account review (instead of the daily run)")
    review.add_argument("--review-accounts", action="store_true",
                        help="propose accounts to remove and discover new ones (proposals go to Supabase)")
    review.add_argument("--no-cleanup", action="store_true", help="skip the removal proposals")
    review.add_argument("--no-discovery", action="store_true", help="skip the discovery of new accounts")
    review.add_argument("--max-candidates", type=int, default=None,
                        help="max discovered accounts to check in the browser (default: HARCERZ_DISCOVERY_MAX_CANDIDATES)")
    review.add_argument("--dry-run", action="store_true", help="print the proposals without saving them")
    args = parser.parse_args()

    setup_logging(args.verbose)
    # imported here so `import harcerz_zwiadowca` stays light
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
