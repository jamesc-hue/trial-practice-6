#!/usr/bin/env bash
# Fixed helpers: git for the record branch, and GitHub's API. Sourced by the other scripts. The
# job token travels in the environment or on a file descriptor. It is never written to disk and
# never placed on a command line.

retry() {          # run a command up to three times, ten seconds apart
  local try
  for try in 1 2 3; do
    if "$@"; then return 0; fi
    if [ "$try" -lt 3 ]; then sleep 10; fi
  done
  return 1
}

git_auth() {
  : "${GH_TOKEN:?the job token is missing}"
  export GIT_TERMINAL_PROMPT=0
  export GIT_CONFIG_COUNT=1
  export GIT_CONFIG_KEY_0="http.https://github.com/.extraheader"
  export GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)"
}

branch_fetch() {   # $1 = branch, $2 = folder (replaced)
  git_auth
  rm -rf "$2"
  git -c init.defaultBranch=work init -q "$2"
  retry git -C "$2" fetch -q --depth 1 "https://github.com/${GITHUB_REPOSITORY}.git" "refs/heads/$1"
  git -C "$2" checkout -q -B "$1" FETCH_HEAD
}

branch_push() {    # $1 = branch, $2 = folder, $3 = message. An ordinary push: never forced.
  git_auth
  git -C "$2" add -A
  if git -C "$2" diff --cached --quiet; then
    echo "nothing new to record on $1"
    return 0
  fi
  git -C "$2" -c user.name="trial-controller" -c user.email="trial-controller@users.noreply.github.com" \
    commit -q -m "$3"
  retry git -C "$2" push -q "https://github.com/${GITHUB_REPOSITORY}.git" "HEAD:refs/heads/$1"
}

gh_api() {         # $1 = path under this repository (may be empty), $2 = file for the reply. Prints the HTTP status.
  : "${GH_TOKEN:?the job token is missing}"
  curl -sS --max-time 60 -o "$2" -w '%{http_code}' --config - \
    "${GITHUB_API_URL}/repos/${GITHUB_REPOSITORY}$1" <<EOF
header = "Authorization: Bearer ${GH_TOKEN}"
header = "Accept: application/vnd.github+json"
header = "X-GitHub-Api-Version: 2026-03-10"
EOF
}

gh_api_post() {    # $1 = path, $2 = file holding the JSON to send, $3 = file for the reply. Prints the HTTP status.
  : "${GH_TOKEN:?the job token is missing}"
  curl -sS --max-time 60 -o "$3" -w '%{http_code}' -X POST --data-binary "@$2" --config - \
    "${GITHUB_API_URL}/repos/${GITHUB_REPOSITORY}$1" <<EOF
header = "Authorization: Bearer ${GH_TOKEN}"
header = "Accept: application/vnd.github+json"
header = "X-GitHub-Api-Version: 2026-03-10"
header = "Content-Type: application/json"
EOF
}
