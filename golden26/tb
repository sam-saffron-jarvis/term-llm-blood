#!/bin/bash
cli="$HOME/.local/bin/term-llm-blood"
if [ "$#" -eq 0 ]; then
  if [ -t 0 ]; then
    printf 'Blood · ask a question, or run tb chat for a conversation\n> ' >&2
    IFS= read -r question || exit 0
    [ -n "$question" ] || exit 0
    set -- ask -- "$question"
  else
    set -- ask
  fi
fi
case "$1" in
  --config) [ "$#" -ge 2 ] && [ -n "$2" ] || exec "$cli" "$@"; export TERM_LLM_CONFIG="$2"; shift 2 ;;
  --config=) exec "$cli" "$@" ;;
  --config=*) export TERM_LLM_CONFIG="${1#--config=}"; shift ;;
esac
# Keep global history flags ahead of the command without losing the local
# model default or exec's print-only guard.
history_flags=()
while (( $# )); do
  case "$1" in
    --session-db) (( $# >= 2 )) || break; history_flags+=("$1" "$2"); shift 2 ;;
    --session-db=*|--no-session|--no-session=*) history_flags+=("$1"); shift ;;
    *) break ;;
  esac
done
case "${1-}" in
  exec) shift; set -- exec --print-only "$@" ;;
  ask|chat|serve|jobs|db|memory|providers|models|mcp|image|agents|skills|sessions|swarm|edit|help|config|version|-h|--help|--version|'') ;;
  *) set -- ask "$@" ;;
esac
# Keep the shortcut's local text model without changing the Go default provider.
# Explicit configs are authoritative, and later -p flags still win.
if [ -z "${TERM_LLM_CONFIG-}" ] && [ "${XDG_CONFIG_HOME:-$HOME/.config}" = "$HOME/.config" ]; then
  case "${1-}" in
    serve) if [[ ${2-} != proxy && ${2-} != jobs ]]; then shift; set -- serve -p "ollama:${BLOOD_MODEL:-qwen3.5:9b}" "$@"; fi ;;
    ask|exec|chat) cmd=$1; shift; set -- "$cmd" -p "ollama:${BLOOD_MODEL:-qwen3.5:9b}" "$@" ;;
  esac
fi
exec "$cli" "${history_flags[@]}" "$@"
