# RunGuard

[简体中文](README_CN.md) · Linux · Python 3.10+ · Git 2.28+ · Apache-2.0

Check a scheduled job against an approved Git commit just before launch. RunGuard can manage several jobs from one policy, including deployments with no local `.git` directory. Version 0.2.0 is a preflight tool for small, file-based applications.

| Situation | Decision |
| --- | --- |
| Selected files match the release | `OK`, start |
| Upstream changed those files, installed release still matches | `PENDING`, start |
| Local edit, extra matching file, missing file or missing approval | `BLOCKED`, do not start |
| Fetch fails | Use a previously fetched snapshot within its TTL, visibly marked `cached`. Otherwise block. |

## Try it locally

From a checkout of this repository, install into a dedicated environment. The demo uses a temporary Git repository. It runs a shell job once, edits its YAML, then verifies that the next launch fails.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
bash examples/demo.sh
python -m unittest discover -s tests -v
```

## Connect a deployment

1. Copy the [example policy](examples/projects.example.yaml) to a private directory outside the application. Edit it for your own remote, branch, paths and allowed command lines. Remove unused projects. Use a read-only SSH deploy key or the system Git credential helper for private repositories.
2. Deploy through your normal release process. Get the full 40-character SHA from the reviewed release record. Approval requires a fresh fetch, a commit reachable from the configured branch and matching local contents.
3. Use the wrapper in the scheduler. Keep deployment and execution mutually exclusive.

```bash
install -d -m 700 ~/.config/runguard
cp -n examples/projects.example.yaml ~/.config/runguard/projects.yaml
# Edit the file before continuing. Set RELEASE_SHA to your approved release.
runguard list
runguard approve worker "${RELEASE_SHA:?set the approved commit}"
runguard status worker
runguard run worker
runguard check --all
```

Repeat approval **after** each reviewed release, rollback or project policy change. Optional `--deployed-at 2025-01-15T09:00:00+08:00` records a supplied deployment timestamp. Approval time is tracked separately. Never automatically approve the current contents of a running directory.

## Policy and CLI

- `repositories` maps aliases to HTTPS or SSH GitHub URLs and branches (default `main`). Absolute paths accept a **trusted** Git mirror for offline labs. Local mirrors offer no independent GitHub provenance.
- `source` is the repository subdirectory (default `.`). `runtime` is the local deployment root. Set both to the corresponding roots for in-place Git checkouts.
- `code` defaults to `["*.py"]`. `config` adds parameter patterns. Both use case-sensitive fnmatch on relative paths, where `*` spans directories. Each pattern must match the approved tree. `map_config` maps exact runtime paths to repository-root paths. Configuration takes precedence over code. Avoid broad exclusions. Never load code from excluded locations.
- `version` reads a dotted YAML/JSON scalar from a selected file. Use only non-sensitive version fields. Without it, the identifier is the Git SHA prefix. Inspect `pending` for scoped updates even if unrelated commits advance the branch.
- `commands` is an array of allowed argument arrays with absolute executable paths. `run worker` uses the first. `run worker -- /usr/bin/python3 job.py` must match exactly. No shell expansion. `deny_env` blocks named overrides even when empty. The application otherwise inherits its environment.
- `runguard init` and `runguard add NAME --url URL --runtime DIR` scaffold a Python policy. Add rewrites YAML as JSON-compatible YAML, losing comments. Commands start empty. The example file is preferable for custom layouts.
- `status`, `check` and `diff` run the same live inspection. Omit the project for all. `history [NAME]` reads local audit events. Put global options before the action: `runguard -c PATH --json --offline check --all`. JSON output uses one object per inspection. A launched job retains its own output and exit status. A blocked check returns 2.
- Git timestamps are committer times for scoped paths on the fetched branch. Local times are maximum mtimes. Generated timestamps use UTC+08:00. Only content checks determine drift. `changes` shows filenames and change types, never parameter values.
- An isolated bare fetch cache, approvals and `audit.jsonl` live in `.runguard/` beside the policy. Use one policy per private directory. Plan space for Git history and rotate logs. The default cache lifetime is 86400 seconds. Set `cache_seconds: 0` to require online checks. Approval never uses fallback.

## Trust boundaries

Protect the launcher, Git configuration, policy, cache, approval receipts and scheduler. Accounts able to rewrite them or launch the program directly can bypass checks. One account running both the job and the verifier is suitable for catching accidental edits. It does not isolate a hostile job. RunGuard has no host-wide enforcement, signature verification or continuous monitoring.

Only selected regular files are compared byte-for-byte using SHA-256. Unexcluded symlinks are rejected. Keep dependencies, interpreters, generated files and inputs under separate controls. Use immutable release directories to reduce changes between verification and execution. Git LFS, submodules, build transformations and large model files are outside the intended scope. A branch ancestor proves reachability, not code review. Protect release approvals separately.

Reports are local and may contain filenames, project names, versions and commit IDs. Do not publish policies, caches or logs. Git fetch and optional PushPlus alerts are the only remote operations.

## Automated releases and alerts (0.2.0)

Set `receipt_file: state/release.json` on a managed project. Its deployer writes a JSON object with `app` (project ID), `branch` (for example `origin/main`), `commit` (full SHA) and `deployed_at` (ISO timestamp with offset). The deployer must obtain the SHA independently from the trusted branch. Never derive it from the running directory.

1. Take an exclusive flock on `.runguard/deployment.lock` beside the policy before replacing files. Keep a backup and run staging tests.
2. Deploy the exact Git revision and atomically replace the receipt. Still under that lock, call `runguard release worker "$RELEASE_SHA"`. A live fetch must yield exactly that tip. Restore the previous deployment and receipt if validation fails.
3. On unchanged releases call only `runguard check worker`. Use `runguard run worker` in the scheduler. It inherits a shared deployment lock across execution. Keep approval authority out of the job. Managed projects reject ordinary `approve`. A rollback requires a new revert commit.
4. `optional_config: ["override.yaml"]` monitors config files that may be absent upstream. A local-only addition blocks launch.

To opt in to PushPlus, put tokens (one per line) in a private regular file named `pushplus.tokens` beside the policy, owned by the verifier with mode 600. On a blocked inspection RunGuard sends the project ID, action, time, reason and counts over HTTPS. It omits actual values, file names and host data. Accepted alerts are suppressed for 15 minutes per unchanged incident until a passing check. Delivery failure never permits launch. The local journal records delivery status. A missing executable or unreadable policy requires external monitoring.
