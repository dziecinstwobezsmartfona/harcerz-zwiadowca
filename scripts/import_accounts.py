"""Load config/accounts.yaml into the agent's memory and list the tracked accounts.

Usage:  uv run python scripts/import_accounts.py
"""

from harcerz_socjalny import config
from harcerz_socjalny.memory import Memory


def main() -> None:
    with Memory(config.HARCERZ_MEMORY_DB) as mem:
        added = mem.import_accounts(config.PROJECT_ROOT / "config" / "accounts.yaml")
        print(f"{added} new account(s) added.\n")
        for acc in mem.list_accounts():
            print(f"[{acc['id']}] {acc['status']:<9} {acc['platform']:<9} {acc['url']}  {acc['name'] or ''}")


if __name__ == "__main__":
    main()
