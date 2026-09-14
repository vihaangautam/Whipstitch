#!/usr/bin/env bash
# Deploy a commit to this VM, rolling back to the previous one if the API doesn't come up healthy.
#
#   scripts/deploy.sh <commit-sha | branch | tag>
#
# Runs on the VM (the GitHub Actions deploy job calls it over SSH). The VM's .env files are
# gitignored, so the forced checkout below never touches secrets.
#
# Everything lives inside main(), called on the last line. Bash reads a script as it executes,
# and this script checks out other commits — possibly containing a different deploy.sh — while
# it is still running. Wrapping it in a function makes bash parse the whole file first.
set -euo pipefail

main() {
  local ref="${1:?usage: deploy.sh <commit-sha | branch | tag>}"
  local app_dir="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
  local previous target

  if ! [[ "$ref" =~ ^[A-Za-z0-9._/-]+$ ]]; then
    echo "refusing suspicious ref: $ref" >&2
    return 2
  fi

  cd "$app_dir"
  git fetch --prune --tags origin
  previous="$(git rev-parse HEAD)"
  # Branch names resolve against the fresh fetch; bare SHAs and tags resolve as-is.
  target="$(git rev-parse --verify --quiet "origin/$ref^{commit}" || git rev-parse --verify "$ref^{commit}")"

  echo "==> deploying ${target} (currently ${previous})"
  release "$target"

  if healthy; then
    echo "==> healthy on ${target}"
    docker image prune -f >/dev/null
    return 0
  fi

  echo "==> ${target} did not become healthy; recent logs:" >&2
  compose logs --tail 60 api worker >&2 || true

  if [[ "$previous" == "$target" ]]; then
    echo "==> nothing to roll back to (previous commit is the same)" >&2
    return 1
  fi

  echo "==> rolling back to ${previous}" >&2
  release "$previous"
  if healthy; then
    echo "==> rolled back; ${previous} is serving" >&2
  else
    echo "==> ROLLBACK ALSO UNHEALTHY — manual attention needed" >&2
  fi
  return 1
}

compose() { docker compose -f docker-compose.prod.yml "$@"; }

release() {
  git checkout --force --detach "$1"
  compose build api
  compose up -d --remove-orphans
}

healthy() {
  local attempts="${HEALTH_ATTEMPTS:-36}" i  # x 5s = 3 minutes, room for migrations on boot
  for ((i = 1; i <= attempts; i++)); do
    if compose exec -T api curl -fsS --max-time 5 http://127.0.0.1:8000/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 5
  done
  return 1
}

main "$@"; exit $?
