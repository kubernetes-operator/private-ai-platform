#!/usr/bin/env python3
"""공용 Gateway에 Private AI 도메인 리스너(https-pai-*)만 추가/교체/제거한다. 다른 리스너는 건드리지 않는다.

사용:
  python3 scripts/lab/gateway_listeners.py llm.example.com ai.example.internal [--dry-run]
  python3 scripts/lab/gateway_listeners.py --remove [--dry-run]       # 원복
환경: GATEWAY_NAME(기본 gateway), GATEWAY_NAMESPACE(기본 default), LAB_NAMESPACE(기본 private-ai-lab),
      TLS_SECRET(기본 pai-domain-tls)
"""
import json
import os
import re
import subprocess
import sys

GW, GW_NS = os.getenv("GATEWAY_NAME", "gateway"), os.getenv("GATEWAY_NAMESPACE", "default")
NS, SECRET = os.getenv("LAB_NAMESPACE", "private-ai-lab"), os.getenv("TLS_SECRET", "pai-domain-tls")
PREFIX = "https-pai"


def listener_name(host):
    return f"{PREFIX}-{re.sub(r'[^a-z0-9-]', '-', host.split('.')[0])}"[:63]


def ops_for(listeners, hosts):
    ops = [{"op": "test", "path": "/spec/listeners", "value": listeners}]  # 동시 변경 방지
    for i in sorted((i for i, l in enumerate(listeners) if l["name"].startswith(PREFIX)), reverse=True):
        ops.append({"op": "remove", "path": f"/spec/listeners/{i}"})
    for h in hosts:
        ops.append({"op": "add", "path": "/spec/listeners/-", "value": {
            "name": listener_name(h), "protocol": "HTTPS", "port": 443, "hostname": h,
            "tls": {"mode": "Terminate", "certificateRefs": [{"group": "", "kind": "Secret", "name": SECRET, "namespace": NS}]},
            "allowedRoutes": {"namespaces": {"from": "Selector",
                                             "selector": {"matchLabels": {"kubernetes.io/metadata.name": NS}}}}}})
    return ops


def main(argv):
    dry = "--dry-run" in argv
    hosts = [a for a in argv if not a.startswith("--")]
    if "--remove" not in argv and not hosts:
        sys.exit(__doc__)
    for h in hosts:
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", h):
            sys.exit(f"invalid host: {h}")
    gw = json.loads(subprocess.run(["kubectl", "get", "gateway", GW, "-n", GW_NS, "-o", "json"],
                                   check=True, capture_output=True, text=True).stdout)
    taken = {l.get("hostname") for l in gw["spec"]["listeners"] if not l["name"].startswith(PREFIX)}
    clash = [h for h in hosts if h in taken]
    if clash:
        sys.exit(f"다른 리스너가 이미 사용하는 호스트: {clash}")
    ops = ops_for(gw["spec"]["listeners"], [] if "--remove" in argv else hosts)
    cmd = ["kubectl", "patch", "gateway", GW, "-n", GW_NS, "--type", "json", "-p", json.dumps(ops),
           "-o", "jsonpath={range .spec.listeners[*]}{.name} {.hostname}{\"\\n\"}{end}"]
    if dry:
        cmd.append("--dry-run=server")
    print(subprocess.run(cmd, check=True, capture_output=True, text=True).stdout, end="")


if __name__ == "__main__":
    main(sys.argv[1:])
