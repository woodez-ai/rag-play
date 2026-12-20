#!/bin/bash
# Start, stop, restart or check the Wood Expenses web UI (Django, `rag web`).
#
# Runs the server inside the repo's Python virtual environment (.venv), detached
# from the launching shell, so it survives Terminal/Finder closing.
#
#   ./scripts/ragplay-app.sh start [--port 8000] [--no-open]
#   ./scripts/ragplay-app.sh stop
#   ./scripts/ragplay-app.sh restart
#   ./scripts/ragplay-app.sh status
#   ./scripts/ragplay-app.sh menu     # what the Desktop icon runs: pick an action
#
# State lives in .run/ (gitignored): web.pid, web.port, web.log.

set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO/.venv"
RUN_DIR="$REPO/.run"
PID_FILE="$RUN_DIR/web.pid"
PORT_FILE="$RUN_DIR/web.port"
LOG_FILE="$RUN_DIR/web.log"
DEFAULT_PORT=8000

mkdir -p "$RUN_DIR"

note() { printf '%s\n' "$*"; }
die()  { printf '%s\n' "$*" >&2; exit 1; }

# --- is the recorded process still our server? -------------------------------
running_pid() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null)"
    [ -n "$pid" ] || return 1
    # Still alive, and still the rag web process (not a recycled pid)?
    ps -o command= -p "$pid" 2>/dev/null | grep -q "ragplay\|rag web\|runserver" || return 1
    printf '%s' "$pid"
}

current_port() {
    if [ -f "$PORT_FILE" ]; then cat "$PORT_FILE"; else printf '%s' "$DEFAULT_PORT"; fi
}

# --- commands ----------------------------------------------------------------
cmd_start() {
    local port="$DEFAULT_PORT" open_flag="--open"
    while [ $# -gt 0 ]; do
        case "$1" in
            --port) port="${2:-$DEFAULT_PORT}"; shift 2 ;;
            --port=*) port="${1#*=}"; shift ;;
            --no-open) open_flag="--no-open"; shift ;;
            *) die "start: unknown option $1" ;;
        esac
    done

    local pid
    if pid="$(running_pid)"; then
        note "Wood Expenses is already running (pid $pid) on http://127.0.0.1:$(current_port)/"
        [ "$open_flag" = "--open" ] && open "http://127.0.0.1:$(current_port)/"
        return 0
    fi

    [ -x "$VENV/bin/rag" ] || die "No $VENV/bin/rag — create the venv and \`uv pip install -e '.[web]'\` first."

    # Anything else already on this port? Don't fight it.
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
        die "Port $port is already in use by another process. Try: $0 start --port 8001"
    fi

    : > "$LOG_FILE"
    # setsid-equivalent: new session so closing the launcher doesn't kill it.
    (
        cd "$REPO" || exit 1
        exec "$VENV/bin/rag" web --port "$port" "$open_flag"
    ) >>"$LOG_FILE" 2>&1 &
    local new_pid=$!
    printf '%s' "$new_pid" > "$PID_FILE"
    printf '%s' "$port" > "$PORT_FILE"
    disown "$new_pid" 2>/dev/null

    # Wait (up to ~15s) for the port to start listening before claiming success.
    local i
    for i in $(seq 1 60); do
        if ! kill -0 "$new_pid" 2>/dev/null; then
            note "Wood Expenses failed to start. Last lines of $LOG_FILE:"
            tail -n 20 "$LOG_FILE"
            rm -f "$PID_FILE"
            return 1
        fi
        if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
            note "Wood Expenses is running (pid $new_pid) on http://127.0.0.1:$port/"
            return 0
        fi
        sleep 0.25
    done
    note "Started (pid $new_pid) but port $port is not listening yet. See $LOG_FILE."
    return 1
}

cmd_stop() {
    local pid port
    port="$(current_port)"
    if pid="$(running_pid)"; then
        kill "$pid" 2>/dev/null
        local i
        for i in $(seq 1 40); do
            kill -0 "$pid" 2>/dev/null || break
            sleep 0.25
        done
        kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
        rm -f "$PID_FILE"
        note "Wood Expenses stopped (was pid $pid)."
        return 0
    fi
    rm -f "$PID_FILE"
    # No pid file, but something of ours may still hold the port.
    local stray
    stray="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null | head -n 1)"
    if [ -n "$stray" ] && ps -o command= -p "$stray" 2>/dev/null | grep -q "ragplay\|rag web\|runserver"; then
        kill "$stray" 2>/dev/null
        note "Wood Expenses stopped (stray pid $stray on port $port)."
        return 0
    fi
    note "Wood Expenses is not running."
    return 0
}

cmd_status() {
    local pid port
    port="$(current_port)"
    if pid="$(running_pid)"; then
        note "running — pid $pid, http://127.0.0.1:$port/"
        return 0
    fi
    note "stopped"
    return 1
}

cmd_restart() {
    local port
    port="$(current_port)"
    cmd_stop
    sleep 1
    cmd_start --port "$port" "$@"
}

# --- the Desktop icon: one menu with every action --------------------------
# AppleScript strings are double-quoted, so flatten any quote in our own text.
as_quote() { printf '%s' "$1" | tr '"\\' "''"; }

alert() {
    osascript -e 'tell me to activate' \
              -e "display alert \"Wood Expenses\" message \"$(as_quote "$1")\" as ${2:-informational}" \
              >/dev/null 2>&1
}

notify() {
    osascript -e "display notification \"$(as_quote "$1")\" with title \"Wood Expenses\"" \
              >/dev/null 2>&1
}

cmd_menu() {
    local pid port prompt items default
    port="$(current_port)"
    if pid="$(running_pid)"; then
        prompt="Running on http://127.0.0.1:$port/  (pid $pid)"
        items='"Open in browser", "Restart", "Stop", "Show log"'
        default="Open in browser"
    else
        prompt="Not running."
        items='"Start", "Show log"'
        default="Start"
    fi

    # RAGPLAY_MENU_CHOICE skips the dialog; it is there so the menu can be tested.
    local choice="${RAGPLAY_MENU_CHOICE:-}"
    if [ -z "$choice" ]; then
        choice="$(osascript -e 'tell me to activate' \
            -e "choose from list {$items} with title \"Wood Expenses\" with prompt \"$prompt\" default items {\"$default\"} OK button name \"Go\" cancel button name \"Close\"" \
            2>/dev/null)"
    fi
    # "false" (cancelled) or empty: nothing to do.
    if [ -z "$choice" ] || [ "$choice" = "false" ]; then
        return 0
    fi

    local out rc
    case "$choice" in
        "Open in browser")
            open "http://127.0.0.1:$port/"
            return 0 ;;
        "Show log")
            if [ -s "$LOG_FILE" ]; then open -t "$LOG_FILE"; else alert "The log is empty — the server has not run yet."; fi
            return 0 ;;
        Start)   out="$(cmd_start 2>&1)";   rc=$? ;;
        Stop)    out="$(cmd_stop 2>&1)";    rc=$? ;;
        Restart) out="$(cmd_restart 2>&1)"; rc=$? ;;
        *) return 0 ;;
    esac

    if [ "$rc" -eq 0 ]; then
        notify "$out"
    else
        alert "$choice failed.

$out" critical
    fi
    return "$rc"
}

case "${1:-}" in
    start)   shift; cmd_start "$@" ;;
    stop)    shift; cmd_stop ;;
    restart) shift; cmd_restart "$@" ;;
    status)  shift; cmd_status ;;
    menu)    shift; cmd_menu ;;
    *) die "usage: $0 {start|stop|restart|status|menu} [--port N] [--no-open]" ;;
esac
