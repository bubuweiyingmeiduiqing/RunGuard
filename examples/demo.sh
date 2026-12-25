#!/usr/bin/env bash
# Disposable local demo. No network, user configuration or credentials.
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
git init -qb main repo
printf 'printf "hello\\n"\n' >repo/job.sh
echo 'meta: {version: "1.0.0"}' >repo/options.yaml
git -C repo add .
git -C repo -c user.name=Demo -c user.email=test@example.invalid commit -qm initial
mkdir service
cp repo/job.sh repo/options.yaml service/
cat >projects.yaml <<EOF
repositories:
  example: {url: "$tmp/repo"}
projects:
  demo:
    repository: example
    runtime: "$tmp/service"
    code: ["*.sh"]
    config: ["options.yaml"]
    version: {file: options.yaml, field: meta.version}
    commands: [[/bin/bash, job.sh]]
EOF
guard() { runguard -c "$tmp/projects.yaml" "$@"; }
guard approve demo "$(git -C repo rev-parse HEAD)"
guard run demo
echo 'extra: true' >>service/options.yaml
if guard run demo; then
  echo "Unexpected launch" >&2
  exit 1
else
  test "$?" = 2
fi
echo "Demo passed: the altered job was blocked."
