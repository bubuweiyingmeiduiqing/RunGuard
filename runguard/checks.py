"""Compare selected runtime files to Git objects, without importing the app."""
import fnmatch
import hashlib
import json
import os
import re
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .git import Block, digest, require, save


def stamp(value):
    if value is None or value == "":
        return None
    return datetime.fromtimestamp(float(value), timezone(timedelta(hours=8))).isoformat(
        timespec="seconds")


def relative(value):
    require(isinstance(value, str) and value and not value.startswith("/")
            and ".." not in value.split("/") and str(Path(value)) == value,
            "invalid relative path")
    return value


def matches(name, patterns):
    return any(fnmatch.fnmatchcase(name, pat) or
               (pat.startswith("**/") and fnmatch.fnmatchcase(name, pat[3:]))
               for pat in patterns)


class Scope:
    def __init__(self, policy):
        self.root = Path(policy["runtime"]).expanduser()
        require(self.root.is_absolute() and self.root.resolve() == self.root
                and self.root.is_dir(), "invalid or linked runtime directory")
        self.source = relative(policy.get("source", "."))
        self.prefix = "" if self.source == "." else self.source + "/"
        self.code = policy.get("code", ["*.py"])
        self.config = policy.get("config", [])
        self.optional = policy.get("optional_config", [])
        self.exclude = [".git", "*/__pycache__", "__pycache__"] + policy.get("exclude", [])
        for group in (self.code, self.config, self.optional, self.exclude):
            require(isinstance(group, list) and all(isinstance(x, str) and x for x in group),
                    "invalid patterns")
        self.mapping = {relative(k): relative(v)
                        for k, v in policy.get("map_config", {}).items()}
        self.version = policy.get("version")

    def ignored(self, name):
        return any(matches(str(p), self.exclude) or matches(str(p) + "/", self.exclude)
                   for p in (Path(name), *Path(name).parents) if str(p) != ".")

    def kind(self, name):
        if self.ignored(name):
            return None
        if name in self.mapping or matches(name, self.config + self.optional):
            return "config"
        if matches(name, self.code):
            return "code"
        return None

    def select(self, tree):
        chosen = {}
        for path, (mode, oid) in tree.items():
            if path.startswith(self.prefix):
                name = path[len(self.prefix):]
                kind = self.kind(name)
                if kind:
                    require(mode.startswith("100"), "unsupported Git entry")
                    chosen[name] = (kind, path, oid)
        for name, path in self.mapping.items():
            require(not self.ignored(name) and
                    (name not in chosen or chosen[name][1] == path), "ambiguous mapping")
            if path in tree:
                mode, oid = tree[path]
                require(mode.startswith("100"), "unsupported config entry")
                chosen[name] = ("config", path, oid)
        return chosen

    def local(self):
        def fail(error):
            raise error

        files = {}
        for base, dirs, names in os.walk(self.root, onerror=fail):
            for entry in dirs[:] + names:
                path = Path(base) / entry
                name = path.relative_to(self.root).as_posix()
                if self.ignored(name):
                    if entry in dirs:
                        dirs.remove(entry)
                    continue
                info = path.lstat()
                require(not stat.S_ISLNK(info.st_mode), "symlink in monitored tree")
                kind = self.kind(name)
                if kind and entry in names:
                    require(stat.S_ISREG(info.st_mode), "unsupported local entry")
                    h = hashlib.sha256()
                    with path.open("rb") as data:
                        for chunk in iter(lambda: data.read(131072), b""):
                            h.update(chunk)
                    files[name] = (kind, info.st_mtime, h.hexdigest())
        return files

    def get_version(self, data, commit):
        if not self.version:
            return "git:" + commit[:12]
        value = yaml.safe_load(data)
        for key in self.version["field"].split("."):
            value = value[key]
        require(type(value) in (str, float, int) and
                re.fullmatch(r"[\w.+-]{1,80}", str(value)), "invalid version")
        return str(value)


def inspect(home, name, policy, mirror, report, approve=None, deployed=None):
    now = int(time.time())
    pin = home / (name + ".json")
    scope = Scope(policy)
    key = digest(json.dumps([mirror.key, policy], sort_keys=True).encode())
    report.update(head=mirror.head, last_fetch_at=stamp(mirror.fetched), cached=mirror.cached)
    if approve is not None:
        require(not mirror.cached, "approval requires a fresh fetch")
        if deployed:
            dt = datetime.fromisoformat(deployed)
            require(dt.tzinfo and dt.timestamp() <= now + 1, "invalid deployment time")
        receipt = dict(key=key, commit=approve, approved_at=stamp(now), deployed_at=deployed)
    else:
        require(pin.is_file(), "approval required")
        receipt = json.loads(pin.read_bytes())
        require(receipt["key"] == key, "policy changed; approval required")
    commit = receipt["commit"]
    mirror.verify(commit, int(policy.get("cache_seconds", 86400)))
    previous = home / (name + ".verified")
    if previous.exists():
        verified = json.loads(previous.read_bytes())
        if verified["key"] == key and verified["commit"] == commit:
            receipt["last_verified_at"] = verified["time"]
    report.update(commit=commit, approved_at=receipt["approved_at"],
                  deployed_at=receipt["deployed_at"],
                  last_verified_at=receipt.get("last_verified_at"))
    expected = scope.select(mirror.tree(commit))
    latest = scope.select(mirror.tree(mirror.head))
    require(expected and set(scope.mapping) <= set(expected), "empty or incomplete baseline")
    for pattern in scope.code + scope.config:
        require(any(matches(n, [pattern]) for n in expected), "unmatched baseline rule")
    local = scope.local()
    report["pending"] = latest != expected
    for group in ("code", "config"):
        paths = {path for tree in (latest, expected)
                 for kind, path, _ in tree.values() if kind == group}
        report["github_" + group + "_time"] = stamp(mirror.changed_at(paths))
        report["local_" + group + "_mtime"] = stamp(max(
            (t for kind, t, data in local.values() if kind == group), default=None))
    diff = {}
    for file in sorted(expected.keys() | local.keys()):
        if file not in expected:
            diff[file] = "added"
        elif file not in local:
            diff[file] = "missing"
        elif local[file][2] != mirror.fingerprint(expected[file][2]):
            diff[file] = "modified"
    report["changes"] = diff
    report["approved_tree_sha256"] = digest(json.dumps(
        {path: mirror.fingerprint(meta[2]) for path, meta in expected.items()},
        sort_keys=True).encode())
    if scope.version:
        file = relative(scope.version["file"])
        require(file in expected, "version file outside scope")
        report["approved_version"] = scope.get_version(mirror.blob(expected[file][2]), commit)
        try:
            require(file in local, "missing version")
            report["local_version"] = scope.get_version((scope.root / file).read_bytes(), commit)
        except (ValueError, TypeError, LookupError, yaml.YAMLError, Block):
            report["local_version"] = None
            raise Block("invalid local version") from None
        try:
            report["github_version"] = scope.get_version(mirror.blob(latest[file][2]), mirror.head)
        except (ValueError, TypeError, LookupError, yaml.YAMLError, Block):
            report["github_version"] = None
    else:
        report["approved_version"] = scope.get_version(None, commit)
        report["local_version"] = None if diff else report["approved_version"]
        report["github_version"] = scope.get_version(None, mirror.head)
    require(not diff, "runtime differs from approved release")
    require(isinstance(policy.get("deny_env", []), list), "deny_env must be a list")
    for variable in policy.get("deny_env", []):
        require(variable not in os.environ, "forbidden environment override")
    receipt["last_verified_at"] = stamp(now)
    if approve is not None:
        save(pin, receipt)
    save(home / (name + ".verified"), {"key": key, "commit": commit, "time": stamp(now)})
    report.update(last_verified_at=stamp(now), status="PENDING" if report["pending"] else "OK")
    return scope.root
