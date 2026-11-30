# harcerz-socjalny

## Scheduling (Linux)

The digest and the account review can run by themselves as systemd user timers (no root needed).
Log in to Facebook first (`uv run python scripts/login.py`) and fill in `.env`, then:

```bash
scripts/install_schedule.sh            # asks how often and when; re-run to change the schedule
scripts/install_schedule.sh --dry-run  # only show the unit files it would write
scripts/uninstall_schedule.sh          # remove the schedule (data/ and .env stay)
```

Scheduled runs are headless, never overlap (shared lock) and catch up on a run missed while the computer was off.

```bash
systemctl --user list-timers 'harcerz-*'                  # next runs
systemctl --user start --no-block harcerz-digest.service  # run the digest now
journalctl --user -u harcerz-digest -f                    # follow the log
```
