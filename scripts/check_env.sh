#!/usr/bin/env bash
# Phase 0 environment check. Rerunnable: `bash scripts/check_env.sh`
# Prints each required tool's version and whether it meets the project minimum.
set -u
ok=0
pass() { printf "  [PASS] %s\n" "$1"; }
fail() { printf "  [FAIL] %s\n" "$1"; ok=1; }

echo "Host: $(uname -sm), macOS $(sw_vers -productVersion 2>/dev/null)"

echo "Docker"
if command -v docker >/dev/null; then
  pass "docker CLI: $(docker --version)"
  if docker info >/dev/null 2>&1; then
    pass "daemon running: arch=$(docker info --format '{{.Architecture}}') mem=$(docker info --format '{{.MemTotal}}' | awk '{printf "%.1f GiB", $1/1073741824}') cpus=$(docker info --format '{{.NCPU}}')"
  else
    fail "daemon not reachable (start Docker Desktop)"
  fi
  docker compose version >/dev/null 2>&1 && pass "$(docker compose version)" || fail "docker compose plugin missing"
else
  fail "docker not installed"
fi

echo "Java (Synthea v4 needs JDK 17+)"
JAVA_BIN="${SYNTHEA_JAVA:-java}"
if command -v "$JAVA_BIN" >/dev/null; then
  v=$("$JAVA_BIN" -version 2>&1 | head -1)
  major=$(echo "$v" | sed -E 's/.*version "([0-9]+).*/\1/')
  if [ "${major:-0}" -ge 17 ] 2>/dev/null; then pass "$JAVA_BIN: $v"; else fail "$JAVA_BIN: $v (need 17+; set SYNTHEA_JAVA to a JDK 17+ java binary)"; fi
else
  fail "java not found"
fi

echo "Python tooling"
command -v uv >/dev/null && pass "$(uv --version)" || fail "uv not installed"
command -v git >/dev/null && pass "$(git --version)" || fail "git not installed"
command -v make >/dev/null && pass "$(make --version | head -1)" || fail "make not installed"

echo "Optional"
command -v ollama >/dev/null && echo "  [info] $(ollama --version 2>&1 | tail -1)" || echo "  [info] ollama not installed"
command -v gh >/dev/null && echo "  [info] $(gh --version | head -1)" || echo "  [info] gh CLI not installed (only needed to create the GitHub repo from the terminal)"

exit $ok
