#!/usr/bin/env bash
# Install (or reconfigure) the scheduled runs of harcerz-zwiadowca as systemd user timers (Linux only).
#
#   scripts/install_schedule.sh            ask for the schedule and install it
#   scripts/install_schedule.sh --dry-run  ask, then only print the unit files (systemd is not touched)
#
# Two jobs: the daily digest (at most once a day) and the account review. Both run headless and share a lock,
# so they never open the browser profile at the same time. Remove with scripts/uninstall_schedule.sh.
set -euo pipefail

DRY_RUN=false
case "${1:-}" in
    "") ;;
    --dry-run) DRY_RUN=true ;;
    -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (use --dry-run or --help)" >&2; exit 2 ;;
esac

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DAYS=(Mon Tue Wed Thu Fri Sat Sun)

die()  { echo "Error: $*" >&2; exit 1; }
warn() { echo "Warning: $*" >&2; }

# ---------- checks ----------
[[ "$(uname -s)" == "Linux" ]] || die "this script works on Linux only."
command -v systemctl >/dev/null || die "systemctl not found (systemd is required)."
command -v systemd-analyze >/dev/null || die "systemd-analyze not found."
FLOCK="$(command -v flock)" || die "flock not found (package util-linux)."
UV="$(command -v uv)" || die "uv not found in PATH."
if ! $DRY_RUN; then
    systemctl --user show-environment >/dev/null 2>&1 \
        || die "cannot talk to the systemd user manager (systemctl --user). Run this in your normal login session."
fi
if [[ ! -f "$REPO/.env" ]]; then
    $DRY_RUN && warn "$REPO/.env not found." || die "$REPO/.env not found: create it first."
fi
if [[ ! -d "$REPO/data/browser-profile" ]]; then
    $DRY_RUN && warn "no browser profile." \
        || die "$REPO/data/browser-profile not found: log in first with 'uv run python scripts/login.py'."
fi
if grep -Eq '^[[:space:]]*SUPABASE_DB_URL[[:space:]]*=[[:space:]]*$' "$REPO/.env" 2>/dev/null \
    || ! grep -Eq '^[[:space:]]*SUPABASE_DB_URL[[:space:]]*=' "$REPO/.env" 2>/dev/null; then
    warn "SUPABASE_DB_URL is not set in .env: digests will only land in the local outbox."
fi

# ---------- input helpers ----------
# ask VAR "question" default
ask() {
    local __var=$1 __q=$2 __def=$3 __ans
    if ! read -r -p "$__q [$__def]: " __ans; then
        echo; die "input ended."
    fi
    printf -v "$__var" '%s' "${__ans:-$__def}"
}

# ask_time VAR "question" default -> HH:MM
ask_time() {
    local __var=$1 __q=$2 __def=$3 __t
    while true; do
        ask __t "$__q (HH:MM, 24 h)" "$__def"
        if [[ "$__t" =~ ^([01]?[0-9]|2[0-3]):([0-5][0-9])$ ]]; then
            printf -v "$__var" '%02d:%s' "$((10#${BASH_REMATCH[1]}))" "${BASH_REMATCH[2]}"
            return
        fi
        echo "  Please give a time like 07:00 or 21:30."
    done
}

# normalize_day "wed" -> "Wed" (empty output if not a weekday)
normalize_day() {
    local d="${1,,}"
    d="${d:0:3}"
    for day in "${DAYS[@]}"; do
        [[ "${day,,}" == "$d" && ${#1} -ge 3 ]] && { echo "$day"; return 0; }
    done
    return 0  # unknown day: empty output (a non-zero status would end the script under set -e)
}

# ask_day VAR "question" default -> one weekday
ask_day() {
    local __var=$1 __q=$2 __def=$3 __d __n
    while true; do
        ask __d "$__q (Mon..Sun)" "$__def"
        __n="$(normalize_day "$__d")"
        [[ -n "$__n" ]] && { printf -v "$__var" '%s' "$__n"; return; }
        echo "  Please give a weekday, e.g. Mon or Sunday."
    done
}

# ask_days VAR "question" default -> comma-separated weekdays in week order, e.g. Mon,Wed,Fri
ask_days() {
    local __var=$1 __q=$2 __def=$3 __in __ok __part __n __out __day
    while true; do
        ask __in "$__q (comma-separated, e.g. Mon,Wed,Fri)" "$__def"
        __ok=true; declare -A __chosen=()
        IFS=',' read -ra __parts <<< "${__in// /}"
        for __part in "${__parts[@]}"; do
            [[ -z "$__part" ]] && continue
            __n="$(normalize_day "$__part")"
            if [[ -z "$__n" ]]; then __ok=false; break; fi
            __chosen[$__n]=1
        done
        if $__ok && (( ${#__chosen[@]} > 0 )); then
            __out=""
            for __day in "${DAYS[@]}"; do [[ -n "${__chosen[$__day]:-}" ]] && __out+="${__out:+,}$__day"; done
            printf -v "$__var" '%s' "$__out"
            unset __chosen
            return
        fi
        unset __chosen
        echo "  Please list weekdays like Mon,Wed,Fri."
    done
}

# ask_choice VAR "question" default max
ask_choice() {
    local __var=$1 __q=$2 __def=$3 __max=$4 __c
    while true; do
        ask __c "$__q" "$__def"
        [[ "$__c" =~ ^[1-9]$ ]] && (( __c <= __max )) && { printf -v "$__var" '%s' "$__c"; return; }
        echo "  Please choose 1-$__max."
    done
}

# check_calendar "expr" -> fails if systemd does not accept it
check_calendar() {
    systemd-analyze calendar "$1" >/dev/null 2>&1 || die "systemd rejected the schedule '$1'."
}

next_run() {
    systemd-analyze calendar "$1" 2>/dev/null | sed -n 's/^ *Next elapse: *//p'
}

# ---------- questions ----------
echo "harcerz-zwiadowca: scheduled runs (project: $REPO)"
echo
echo "Daily digest - how often?"
echo "  1) every day"
echo "  2) weekdays (Mon-Fri)"
echo "  3) chosen weekdays"
echo "  4) once a week"
ask_choice DIGEST_FREQ "Choice" 1 4
case "$DIGEST_FREQ" in
    1) DIGEST_DAYS="";        DIGEST_DESC="every day" ;;
    2) DIGEST_DAYS="Mon..Fri"; DIGEST_DESC="Mon-Fri" ;;
    3) ask_days DIGEST_DAYS "Which days" "Mon,Wed,Fri"; DIGEST_DESC="$DIGEST_DAYS" ;;
    4) ask_day DIGEST_DAYS "Which day" "Mon"; DIGEST_DESC="every $DIGEST_DAYS" ;;
esac
ask_time DIGEST_TIME "Digest time" "07:00"
DIGEST_CAL="${DIGEST_DAYS:+$DIGEST_DAYS }*-*-* $DIGEST_TIME:00"
check_calendar "$DIGEST_CAL"

echo
echo "Account review (clean-up proposals + discovery of new accounts) - how often?"
echo "  1) once a week"
echo "  2) once a month"
echo "  3) every day"
echo "  4) never (don't schedule it)"
ask_choice REVIEW_FREQ "Choice" 1 4
REVIEW_CAL=""
case "$REVIEW_FREQ" in
    1) ask_day REVIEW_DAY "Which day" "Sun"; REVIEW_DESC="every $REVIEW_DAY"; REVIEW_PREFIX="$REVIEW_DAY *-*-*" ;;
    2) while true; do
           ask REVIEW_DOM "Day of the month (1-28)" "1"
           [[ "$REVIEW_DOM" =~ ^[0-9]+$ ]] && (( 10#$REVIEW_DOM >= 1 && 10#$REVIEW_DOM <= 28 )) && break
           echo "  Please give a number from 1 to 28."
       done
       REVIEW_DOM=$((10#$REVIEW_DOM))
       REVIEW_DESC="monthly, day $REVIEW_DOM"; REVIEW_PREFIX="$(printf '*-*-%02d' "$REVIEW_DOM")" ;;
    3) REVIEW_DESC="every day"; REVIEW_PREFIX="*-*-*" ;;
    4) REVIEW_DESC="not scheduled" ;;
esac
if [[ "$REVIEW_FREQ" != 4 ]]; then
    ask_time REVIEW_TIME "Review time" "05:00"
    REVIEW_CAL="$REVIEW_PREFIX $REVIEW_TIME:00"
    check_calendar "$REVIEW_CAL"
    if [[ "$REVIEW_TIME" == "$DIGEST_TIME" ]]; then
        warn "digest and review share the time $DIGEST_TIME: when both are due, one waits until the other has finished."
    fi
fi

echo
LINGER=false
if ! $DRY_RUN && [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo no)" == "yes" ]]; then
    echo "Runs also happen while you are logged out (lingering is already on)."
else
    echo "By default the jobs run only while you are logged in; a run missed while the computer"
    echo "was off or asleep starts as soon as it is back."
    ask LINGER_ANS "Run them also while you are logged out? (enables 'loginctl enable-linger') y/N" "n"
    [[ "${LINGER_ANS,,}" == y* ]] && LINGER=true
fi

# ---------- unit files ----------
service_unit() {  # description, extra args
    cat <<EOF
# Generated by scripts/install_schedule.sh - re-run it to change, scripts/uninstall_schedule.sh to remove.
[Unit]
Description=$1

[Service]
Type=oneshot
WorkingDirectory=$REPO
Environment=HARCERZ_HEADLESS=true
# both jobs share this lock, so only one browser uses the profile at a time (waits up to 2 h)
ExecStart="$FLOCK" -w 7200 "$REPO/data/agent.lock" "$UV" run harcerz-zwiadowca$2
TimeoutStartSec=3h
Nice=10
EOF
}

timer_unit() {  # description, OnCalendar
    cat <<EOF
# Generated by scripts/install_schedule.sh - re-run it to change, scripts/uninstall_schedule.sh to remove.
[Unit]
Description=$1

[Timer]
OnCalendar=$2
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
EOF
}

DIGEST_SERVICE="$(service_unit "harcerz-zwiadowca daily digest" "")"
DIGEST_TIMER="$(timer_unit "harcerz-zwiadowca daily digest ($DIGEST_DESC at $DIGEST_TIME)" "$DIGEST_CAL")"
if [[ -n "$REVIEW_CAL" ]]; then
    REVIEW_SERVICE="$(service_unit "harcerz-zwiadowca account review" " --review-accounts")"
    REVIEW_TIMER="$(timer_unit "harcerz-zwiadowca account review ($REVIEW_DESC at $REVIEW_TIME)" "$REVIEW_CAL")"
fi

# ---------- summary ----------
echo
echo "Summary"
echo "  Digest: $DIGEST_DESC at $DIGEST_TIME   (next: $(next_run "$DIGEST_CAL"))"
if [[ -n "$REVIEW_CAL" ]]; then
    echo "  Review: $REVIEW_DESC at $REVIEW_TIME   (next: $(next_run "$REVIEW_CAL"))"
else
    echo "  Review: not scheduled (run it by hand: uv run harcerz-zwiadowca --review-accounts)"
fi
echo "  While logged out: $($LINGER && echo yes || echo "no change")"
echo "  Runs start up to 5 min after the set time; the browser runs headless."

if $DRY_RUN; then
    echo
    for name in digest.service digest.timer review.service review.timer; do
        case "$name" in
            digest.service) body="$DIGEST_SERVICE" ;;
            digest.timer)   body="$DIGEST_TIMER" ;;
            review.service) body="${REVIEW_SERVICE:-}" ;;
            review.timer)   body="${REVIEW_TIMER:-}" ;;
        esac
        [[ -z "$body" ]] && continue
        echo "----- $UNIT_DIR/harcerz-$name -----"
        echo "$body"
    done
    echo
    echo "Dry run: nothing was installed."
    exit 0
fi

echo
ask CONFIRM "Install this schedule? y/N" "n"
[[ "${CONFIRM,,}" == y* ]] || { echo "Nothing changed."; exit 0; }

# ---------- install ----------
echo "Syncing the Python environment (uv sync)..."
(cd "$REPO" && "$UV" sync --quiet)
mkdir -p "$UNIT_DIR" "$REPO/data"

printf '%s\n' "$DIGEST_SERVICE" > "$UNIT_DIR/harcerz-digest.service"
printf '%s\n' "$DIGEST_TIMER"   > "$UNIT_DIR/harcerz-digest.timer"
if [[ -n "$REVIEW_CAL" ]]; then
    printf '%s\n' "$REVIEW_SERVICE" > "$UNIT_DIR/harcerz-review.service"
    printf '%s\n' "$REVIEW_TIMER"   > "$UNIT_DIR/harcerz-review.timer"
else
    systemctl --user disable --now harcerz-review.timer >/dev/null 2>&1 || true
    rm -f "$UNIT_DIR/harcerz-review.service" "$UNIT_DIR/harcerz-review.timer"
fi

systemctl --user daemon-reload
systemctl --user enable harcerz-digest.timer >/dev/null 2>&1
systemctl --user restart harcerz-digest.timer
if [[ -n "$REVIEW_CAL" ]]; then
    systemctl --user enable harcerz-review.timer >/dev/null 2>&1
    systemctl --user restart harcerz-review.timer
fi

if $LINGER; then
    loginctl enable-linger "$USER" \
        || warn "could not enable lingering; run 'loginctl enable-linger $USER' yourself (it may ask for your password)."
fi

echo
echo "Installed."
systemctl --user list-timers 'harcerz-*' --no-pager || true
cat <<EOF

Useful commands:
  Run the digest now:   systemctl --user start --no-block harcerz-digest.service
  Follow the log:       journalctl --user -u harcerz-digest -f
  Review log:           journalctl --user -u harcerz-review
  Next runs:            systemctl --user list-timers 'harcerz-*'
  Change the schedule:  scripts/install_schedule.sh
  Remove it:            scripts/uninstall_schedule.sh
EOF
