"""Load config/accounts.yaml (the seed list) and list the tracked accounts.

Usage:  uv run python scripts/import_accounts.py

With SUPABASE_DB_URL set, accounts go to Supabase (the source of truth): first the accounts already in the
local memory (moving them over, with their status), then the seed list. The daily run copies them back.
Without it (test mode), they go to the local memory only.
Re-importing is safe: existing accounts keep their status, new ones are added.
"""

from harcerz_zwiadowca import config
from harcerz_zwiadowca.accounts import PostgresAccountStore
from harcerz_zwiadowca.memory import Memory

SEED_FILE = config.PROJECT_ROOT / "config" / "accounts.yaml"


def import_local(mem: Memory) -> None:
    added = mem.import_accounts(SEED_FILE)
    print(f"{added} new account(s) added to the local memory ({config.HARCERZ_MEMORY_DB}).\n")
    for acc in mem.list_accounts():
        print(f"[{acc['id']}] {acc['status']:<12} {acc['platform']:<9} {acc['url']}  {acc['name'] or ''}")


def import_supabase(mem: Memory, store: PostgresAccountStore) -> None:
    import yaml

    moved = 0
    for acc in mem.list_accounts():
        _, is_new = store.add_account(
            acc["platform"], acc["url"], name=acc["name"], note=acc["note"], status=acc["status"],
            source=acc["source"], added_at=acc["added_at"],
        )
        moved += is_new
    seeded = 0
    for acc in (yaml.safe_load(SEED_FILE.read_text(encoding="utf-8")) or {}).get("accounts") or []:
        _, is_new = store.add_account(acc["platform"], acc["url"], name=acc.get("name"), note=acc.get("note"), source="seed")
        seeded += is_new
    print(f"Supabase: {moved} account(s) moved from the local memory, {seeded} added from the seed list.\n")
    for acc in store.list_accounts():
        print(f"[{acc['id']}] {acc['status']:<12} {acc['platform']:<9} {acc['url']}  {acc['name'] or ''}")


def main() -> None:
    with Memory(config.HARCERZ_MEMORY_DB) as mem:
        if config.SUPABASE_DB_URL:
            import_supabase(mem, PostgresAccountStore(config.SUPABASE_DB_URL))
        else:
            import_local(mem)


if __name__ == "__main__":
    main()
