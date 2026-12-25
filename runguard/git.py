"""Private bare object caches. Never read the source checkout's working tree."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path


class Block(Exception):
    """A safe diagnostic, with no Git stderr or file contents."""


def require(condition, message):
    if not condition:
        raise Block(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(data, sort_keys=True).encode())
    os.replace(f.name, path)


def git(directory, *args, timeout=30):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_LITERAL_PATHSPECS="1", LC_ALL="C")
    try:
        proc = subprocess.run(
            ["git", "-C", str(directory), *args], env=env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise Block("Git unavailable or timed out") from None
    require(proc.returncode == 0, "Git operation failed")
    return proc.stdout


class Mirror:
    def __init__(self, home, remote, branch, offline=False):
        require(re.fullmatch(r"[\w./-]+", branch) and not branch.startswith("-"),
                "invalid branch")
        require(re.fullmatch(r"(https://github\.com/|git@github\.com:)[\w.-]+/[\w.-]+", remote)
                or Path(remote).is_absolute(), "use a GitHub URL or absolute trusted mirror path")
        self.key = digest(json.dumps([remote, branch]).encode())
        self.path = home / self.key
        self.path.mkdir(mode=0o700, exist_ok=True)
        if not (self.path / "HEAD").exists():
            git(self.path, "init", "--bare", "-q")
        stamp = self.path / "verified.json"
        self.cached = True
        if not offline:
            try:
                git(self.path, "fetch", "-q", "--no-tags", "--no-recurse-submodules",
                    "--", remote, f"+refs/heads/{branch}:refs/heads/snapshot", timeout=60)
            except Block:
                pass
            else:
                head = self.text("rev-parse", "refs/heads/snapshot")
                save(stamp, {"head": head, "time": int(time.time())})
                self.cached = False
        require(stamp.is_file(), "no verified remote snapshot")
        record = json.loads(stamp.read_bytes())
        self.head, self.fetched = record["head"], record["time"]
        self.trees = {}
        self.hashes = {}

    def text(self, *args):
        return git(self.path, *args).decode().strip()

    def verify(self, commit, ttl):
        require(re.fullmatch("[a-f0-9]{40}", commit), "full commit SHA required")
        require(not self.cached or 0 <= time.time() - self.fetched <= ttl,
                "remote snapshot expired")
        try:
            git(self.path, "merge-base", "--is-ancestor", commit, self.head)
        except Block:
            raise Block("release missing from trusted branch history") from None

    def tree(self, ref):
        if ref not in self.trees:
            result = {}
            for item in git(self.path, "ls-tree", "-rz", ref).split(b"\0"):
                if item:
                    info, name = item.split(b"\t", 1)
                    mode, _, oid = info.decode().split()
                    result[name.decode()] = (mode, oid)
            self.trees[ref] = result
        return self.trees[ref]

    def blob(self, oid):
        return git(self.path, "cat-file", "blob", oid)

    def fingerprint(self, oid):
        if oid not in self.hashes:
            self.hashes[oid] = digest(self.blob(oid))
        return self.hashes[oid]

    def changed_at(self, paths):
        if paths:
            return self.text("log", "-1", "--format=%ct", self.head, "--", *sorted(paths))
        return None
