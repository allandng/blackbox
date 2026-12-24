#!/usr/bin/env bash
# The session in docs/demo.svg. Synthetic data only. Needs jq, the embedding
# model, and an LLM server at BLACKBOX_LLM_URL. Re-record with:
#   asciinema rec -c docs/demo.sh -i 2 --cols 96 --rows 34 demo.cast
#   npx svg-term-cli --in demo.cast --out docs/demo.svg --window
set -euo pipefail
cd "$(dirname "$0")/.."
export TZ=America/New_York BLACKBOX_DATA="$(mktemp -d)"
trap 'kill "$api" 2>/dev/null; rm -rf "$BLACKBOX_DATA"' EXIT

say() { printf '\n\033[2m# %s\033[0m\n' "$1"; sleep 1; }
run() { printf '\033[1;32m$\033[0m %s\n' "$1"; sleep 1; eval "$1"; }
ask() {
  printf '\033[1;32m$\033[0m curl -s 127.0.0.1:8377/query --json '"'"'{"question": "%s"}'"'"'\n' "$1"
  curl -s 127.0.0.1:8377/query -H 'content-type: application/json' \
    -d "$(jq -n --arg q "$1" '{question: $q}')" > "$BLACKBOX_DATA/reply.json"
  jq -r '"\n\(.answer)\n\nwindow:    \(.window.start | strflocaltime("%a %H:%M")) to \(.window.end | strflocaltime("%a %H:%M")) (\(.window.how))\ncited:     \(.citations.cited)\ninvented:  \(.citations.unretrieved)"' \
    "$BLACKBOX_DATA/reply.json" | fold -s -w 94
  for _ in 1 2 3 4; do sleep 1.5; printf ' '; done  # time to read; silence is cut
  echo
}

say "A synthetic week: 20,000 events, 44 planted incidents. No real logs."
run "python evals/demo_db.py 2>/dev/null"
say "Start the API. The LLM is ${BLACKBOX_LLM_MODEL:-llama3.2}, on this machine."
printf '\033[1;32m$\033[0m blackbox api &\n'
python -m blackbox api > "$BLACKBOX_DATA/api.log" 2>&1 &
api=$!
until curl -sf 127.0.0.1:8377/stats > /dev/null; do sleep 0.5; done
say "Something that happened (waits for the LLM are cut to 2 seconds)"
ask "Did the update download stall yesterday between 3am and 4am?"
say "Something that did not"
ask "Did the kernel panic today?"
say "It is not always right. How often it is: docs/EVALS.md"
sleep 1; printf ' '
