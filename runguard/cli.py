"""Linux command line interface."""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

import yaml

from .checks import inspect, stamp
from .git import Block, Mirror, require, save


class PolicyLoader(yaml.SafeLoader):
    """A typo or duplicate key must not silently remove a check."""

    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        require(len(data) == len(node.value), "duplicate policy key")
        return data


def load_policy(path):
    result = yaml.load(path.read_bytes(), Loader=PolicyLoader)
    require(set(result) == {"projects", "repositories"}, "invalid policy sections")
    valid = {"repository", "runtime", "source", "code", "config", "exclude",
             "map_config", "version", "commands", "cache_seconds", "deny_env"}
    for project in result["projects"].values():
        require(set(project) <= valid, "unknown project option")
    return result


def parse(argv):
    parser = argparse.ArgumentParser(prog="runguard")
    parser.add_argument("--version", action="version", version="0.1.0")
    parser.add_argument("-c", "--config", type=Path,
                        default=Path.home() / ".config/runguard/projects.yaml")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "status", "diff", "history"):
        p = sub.add_parser(action)
        group = p.add_mutually_exclusive_group()
        group.add_argument("project", nargs="?")
        group.add_argument("--all", action="store_true")
    sub.add_parser("init")
    sub.add_parser("list")
    p = sub.add_parser("add")
    p.add_argument("project")
    p.add_argument("--url", required=True)
    p.add_argument("--runtime", required=True)
    p.add_argument("--source", default=".")
    p.add_argument("--branch", default="main")
    p = sub.add_parser("approve")
    p.add_argument("project")
    p.add_argument("commit")
    p.add_argument("--deployed-at")
    p = sub.add_parser("run")
    p.add_argument("project")
    p.add_argument("command", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def display(row, machine):
    if machine:
        print(json.dumps(row, sort_keys=True), flush=True)
        return
    print(row["project"], row["status"], "cached" if row.get("cached") else "",
          flush=True)
    for key, value in row.items():
        if key not in ("project", "status", "cached"):
            print(f"  {key}: {json.dumps(value)}")
    sys.stdout.flush()


def validate(project):
    require(re.fullmatch(r"[a-zA-Z0-9][\w-]{0,63}", project), "invalid project ID")


def process(args, home, config):
    projects = config["projects"]
    require(isinstance(projects, dict) and projects, "no projects")
    for project in projects:
        validate(project)
    if args.action == "list":
        print("\n".join(projects))
        return 0
    names = [args.project] if args.project else list(projects)
    require(all(x in projects for x in names), "unknown project")
    journal = home / "audit.jsonl"
    if args.action == "history":
        if journal.exists():
            with journal.open() as log:
                for line in log:
                    row = json.loads(line)
                    if row["project"] in names:
                        display(row, args.json)
        return 0

    mirrors = {}
    failed = False
    for name in names:
        policy = projects[name]
        row = dict(project=name, action=args.action, checked_at=stamp(time.time()),
                   status="BLOCKED")
        try:
            alias = policy["repository"]
            if alias not in mirrors:
                repo = config["repositories"][alias]
                mirrors[alias] = Mirror(home, repo["url"], repo.get("branch", "main"),
                                        args.offline)
            if args.action == "run":
                commands = policy["commands"]
                command = args.command or commands[0]
                require(isinstance(command, list) and command and
                        all(isinstance(arg, str) for arg in command)
                        and Path(command[0]).is_absolute() and command in commands,
                        "command must match a configured argv exactly")
            root = inspect(home, name, policy, mirrors[alias], row,
                           getattr(args, "commit", None), getattr(args, "deployed_at", None))
        except Block as exc:
            row.update(status="BLOCKED", reason=str(exc))
        except Exception:
            # Never print arbitrary paths, YAML excerpts, tokens or Git errors.
            row.update(status="BLOCKED", reason="invalid policy, state or unreadable input")
        with journal.open("a", encoding="utf-8") as log:
            log.write(json.dumps(row, sort_keys=True) + "\n")
        display(row, args.json)
        failed |= row["status"] == "BLOCKED"
    if args.action == "run" and not failed:
        os.chdir(root)
        # The lock file descriptor is non-inheritable. No shell or argument expansion.
        os.execv(command[0], command)
    return 2 if failed else 0


def main(argv=None):
    args = parse(argv)
    try:
        policy_file = args.config.expanduser().absolute()
        if args.action == "init":
            policy_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with policy_file.open("x") as f:
                f.write("repositories: {}\nprojects: {}\n")
            return 0
        home = policy_file.parent / ".runguard"
        home.mkdir(mode=0o700, exist_ok=True)
        require(not home.is_symlink() and home.stat().st_uid == os.getuid()
                and home.stat().st_mode & 0o077 == 0, "private state directory required")
        with (home / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            config = load_policy(policy_file)
            if args.action == "add":
                validate(args.project)
                require(args.project not in config["projects"] and
                        args.project not in config["repositories"], "name already used")
                config["repositories"][args.project] = dict(url=args.url, branch=args.branch)
                config["projects"][args.project] = dict(
                    repository=args.project, runtime=str(Path(args.runtime).expanduser().absolute()),
                    source=args.source, code=["*.py"], commands=[])
                # JSON syntax is valid YAML. Reject overwrite by an existing alias.
                save(policy_file, config)
                return 0
            return process(args, home, config)
    except Block as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
    except Exception:
        print("BLOCKED: check configuration, state permissions and executable", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
