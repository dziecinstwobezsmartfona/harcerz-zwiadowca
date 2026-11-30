def main() -> None:
    """CLI: run the daily pipeline once.  uv run harcerz-socjalny [--limit N]"""
    import argparse
    import json
    import logging

    parser = argparse.ArgumentParser(prog="harcerz-socjalny", description="Run the daily digest pipeline once")
    parser.add_argument("--limit", type=int, default=None, help="max accounts to read (default: HARCERZ_MAX_ACCOUNTS)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .pipeline import run_daily  # imported here so `import harcerz_socjalny` stays light

    stats = run_daily(limit=args.limit)
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
