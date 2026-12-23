#!/usr/bin/env bash
# Run a pod script in the background so a closed or dropped web terminal doesn't stop it (D-073).
#
#   bash /workspace/omu-gpu/bg.sh run setup /workspace/omu-gpu/setup_pod.sh
#   bash /workspace/omu-gpu/bg.sh tail setup      # watch; Ctrl+C stops watching, not the script
#   bash /workspace/omu-gpu/bg.sh status setup    # running / finished (exit code) / never started
#
# The script runs in its own session (setsid) with hangups ignored (nohup), stdin from
# /dev/null, and everything it prints in /workspace/logs/<name>.log. Its process id and, when it
# ends, its exit code go to <name>.pid and <name>.exit beside the log. Running the same name
# again while it runs is refused; after it has finished, the old log is kept as <name>.log.1.
# Environment variables are passed through, e.g. OMU_GPU_IDLE_STOP_MINUTES=3 bash bg.sh run ...
set -euo pipefail
LOGS="${OMU_GPU_LOGS:-/workspace/logs}"

die() {
  echo "$*" >&2
  exit 1
}
usage() { die "usage: bg.sh run <name> <script> [args...] | status <name> | tail <name>"; }

running_pid() { # the pid if <name> is running, else nothing
  local pid
  [[ -f "$LOGS/$1.exit" ]] && return 0
  pid="$(cat "$LOGS/$1.pid" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then echo "$pid"; fi
}

run() {
  local name="$1" script="$2" pid
  shift 2
  [[ "$name" =~ ^[a-z0-9-]+$ ]] || die "name: lowercase letters, digits and - only"
  [[ -f "$script" ]] || die "no such script: $script"
  mkdir -p "$LOGS"
  pid="$(running_pid "$name")"
  [[ -z "$pid" ]] || die "$name is already running (pid $pid): bash $0 tail $name"
  if [[ -f "$LOGS/$name.log" ]]; then mv -f "$LOGS/$name.log" "$LOGS/$name.log.1"; fi
  rm -f "$LOGS/$name.exit" "$LOGS/$name.pid"
  local launcher=(nohup)
  if command -v setsid >/dev/null 2>&1; then launcher=(setsid nohup); fi
  # The inner shell records its own pid, runs the script, then records the exit code.
  # shellcheck disable=SC2016 # expanded by the inner shell, not here
  PID_FILE="$LOGS/$name.pid" EXIT_FILE="$LOGS/$name.exit" "${launcher[@]}" bash -c '
    echo $$ >"$PID_FILE"
    bash "$@"
    echo $? >"$EXIT_FILE"
  ' bg "$script" "$@" >"$LOGS/$name.log" 2>&1 </dev/null &
  local i
  for ((i = 0; i < 50; i++)); do
    [[ -s "$LOGS/$name.pid" || -f "$LOGS/$name.exit" ]] && break
    sleep 0.1
  done
  echo "started $name in the background (log: $LOGS/$name.log)."
  echo "Watch it:  bash $0 tail $name    (Ctrl+C stops watching only)"
  echo "Check it:  bash $0 status $name"
}

status() {
  local name="$1" pid
  if [[ -f "$LOGS/$name.exit" ]]; then
    echo "$name: finished, exit code $(cat "$LOGS/$name.exit")"
  elif pid="$(running_pid "$name")" && [[ -n "$pid" ]]; then
    echo "$name: running (pid $pid)"
  elif [[ -f "$LOGS/$name.log" ]]; then
    echo "$name: stopped without an exit code (killed, or the pod restarted)"
  else
    echo "$name: never started"
    return 0
  fi
  echo "-- last lines of $LOGS/$name.log:"
  tail -n 5 "$LOGS/$name.log"
}

main() {
  case "${1:-}" in
    run)
      if [[ $# -lt 3 ]]; then usage; fi
      run "${@:2}"
      ;;
    status)
      if [[ $# -ne 2 ]]; then usage; fi
      status "$2"
      ;;
    tail)
      if [[ $# -ne 2 ]]; then usage; fi
      exec tail -n 50 -F "$LOGS/$2.log"
      ;;
    *) usage ;;
  esac
}
main "$@"
