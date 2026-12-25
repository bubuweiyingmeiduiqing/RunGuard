"""Optional PushPlus notifications. Never import the job or serialize input files."""
import hashlib
import http.client
import json
import os
import stat
import time

from .git import save


def send(token, title, content):
    conn = http.client.HTTPSConnection("www.pushplus.plus", timeout=5)
    try:
        body = json.dumps(dict(token=token, title=title, content=content, template="txt"))
        conn.request("POST", "/send", body, {"Content-Type": "application/json"})
        reply = conn.getresponse()
        return reply.status == 200 and str(json.loads(reply.read(16384))["code"]) == "200"
    finally:
        conn.close()


def notify(home, row):
    """One accepted event per project/reason per 15 minutes. Retry failed sends."""
    marker = home / (row["project"] + ".alert")
    if row["status"] != "BLOCKED":
        marker.unlink(missing_ok=True)
        return "clear"
    token_file = home.parent / "pushplus.tokens"
    tokens = ""
    if token_file.exists():
        info = token_file.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            return "unsafe-token-file"
        tokens = token_file.read_text().strip()
    if not tokens:
        return "unconfigured"
    changes = row.get("changes", {})
    reason = row.get("reason", "verification failed")
    event = hashlib.sha256(json.dumps([changes, reason], sort_keys=True).encode()).hexdigest()
    now = int(time.time())
    if marker.exists():
        try:
            previous = json.loads(marker.read_bytes())
            if previous["id"] == event and 0 <= now - previous["time"] < 900:
                return "deduplicated"
        except (ValueError, TypeError, KeyError):
            pass
    counts = [f"{kind}={list(changes.values()).count(kind)}"
              for kind in ("added", "missing", "modified")]
    content = "\n".join([row["checked_at"], "任务已阻断 / " + row["action"],
                         reason, " ".join(counts), "请在本机查看 runguard history"])
    for token in tokens.replace("\n", ",").split(","):
        try:
            if token.strip() and send(token.strip(), "RunGuard 阻断 · " + row["project"], content):
                save(marker, {"id": event, "time": now})
                return "accepted"
        except Exception:
            continue
    return "failed"
