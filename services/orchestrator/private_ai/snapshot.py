"""공개 릴리스 스냅샷 스키마 검증 (API와 air-gap 반입 스크립트가 공용 사용).

stdlib만 사용한다. 반입 호스트에서 단독 실행 가능:
  python3 snapshot.py validate NEW.json [--previous CURRENT.json] [--max-age-days 30]
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_BYTES = 2_000_000
ALLOWED_REPOS = {
    "kubernetes/kubernetes", "kubernetes-sigs/kubespray", "cilium/cilium", "projectcalico/calico",
    "kubernetes-sigs/gateway-api", "containerd/containerd", "etcd-io/etcd",
}
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


class SnapshotError(ValueError):
    pass


def parse_time(value):
    if not isinstance(value, str) or len(value) > 40:
        raise SnapshotError("time format")
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SnapshotError("time format") from None
    if t.tzinfo is None:
        raise SnapshotError("timezone required")
    return t


def validate(data, previous=None, max_age_days=None, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(data, dict) or set(data) - {"collected_at", "releases", "errors"}:
        raise SnapshotError("top-level schema")
    if not isinstance(data.get("releases"), list) or not isinstance(data.get("errors"), list):
        raise SnapshotError("releases/errors must be lists")
    collected = parse_time(data.get("collected_at"))
    if collected > now + timedelta(hours=1):
        raise SnapshotError("collected_at in the future")
    if max_age_days is not None and now - collected > timedelta(days=max_age_days):
        raise SnapshotError("snapshot too old")
    for r in data["releases"]:
        if not isinstance(r, dict) or set(r) != {"repo", "version", "published_at", "source"}:
            raise SnapshotError("release schema")
        if r["repo"] not in ALLOWED_REPOS:
            raise SnapshotError("repo not allowlisted")
        if not isinstance(r["version"], str) or not VERSION_RE.match(r["version"]):
            raise SnapshotError("version format")
        parse_time(r["published_at"])
        if not isinstance(r["source"], str) or not r["source"].startswith(f"https://github.com/{r['repo']}/releases/"):
            raise SnapshotError("source url not allowlisted")
    for e in data["errors"]:
        if not isinstance(e, dict) or set(e) != {"repo", "error"} or e["repo"] not in ALLOWED_REPOS \
                or not isinstance(e["error"], str) or len(e["error"]) > 64:
            raise SnapshotError("error schema")
    if previous is not None:
        # anti-rollback: 반입본은 현재 적용본보다 반드시 새로워야 한다.
        if collected <= parse_time(previous.get("collected_at")):
            raise SnapshotError("rollback or replay rejected")
    return data


def load(path, **kwargs):
    p = Path(path)
    if p.stat().st_size > MAX_BYTES:
        raise SnapshotError("snapshot too large")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SnapshotError("malformed json") from None
    return validate(data, **kwargs)


def _main(argv):
    if len(argv) < 2 or argv[0] != "validate":
        print("usage: snapshot.py validate NEW.json [--previous CUR.json] [--max-age-days N]", file=sys.stderr)
        return 2
    new, previous, max_age = argv[1], None, None
    rest = argv[2:]
    while rest:
        opt = rest.pop(0)
        if opt == "--previous" and rest:
            prev_path = Path(rest.pop(0))
            previous = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else None
        elif opt == "--max-age-days" and rest:
            max_age = int(rest.pop(0))
        else:
            print("unknown option", file=sys.stderr)
            return 2
    try:
        load(new, previous=previous, max_age_days=max_age)
    except (OSError, SnapshotError) as exc:
        print(f"REJECTED: {exc}", file=sys.stderr)
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
