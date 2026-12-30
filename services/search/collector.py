"""External zone ONLY. Fixed public URLs; no user prompt or internal credential input."""
import json
from datetime import datetime, timezone
from pathlib import Path
import urllib.request
import sys

REPOS = ("kubernetes/kubernetes", "kubernetes-sigs/kubespray", "cilium/cilium", "projectcalico/calico", "kubernetes-sigs/gateway-api", "containerd/containerd", "etcd-io/etcd")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None

def collect():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    result = {"collected_at": datetime.now(timezone.utc).isoformat(), "releases": [], "errors": []}
    for repo in REPOS:
        try:
            request = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases?per_page=30", headers={"User-Agent":"private-ai-public-collector", "Accept":"application/vnd.github+json"})
            with opener.open(request, timeout=30) as resp:
                raw = resp.read(8_000_001)
            if len(raw) > 8_000_000: raise ValueError("Response too large")
            entries = [x for x in json.loads(raw) if not x["draft"] and not x["prerelease"]]
            for x in sorted(entries, key=lambda v:v["published_at"], reverse=True)[:2]:
                result["releases"].append({"repo":repo,"version":x["tag_name"],"published_at":x["published_at"],"source":x["html_url"]})
            if not entries: result["errors"].append({"repo":repo,"error":"No stable releases in first page"})
        except Exception as exc:
            result["errors"].append({"repo":repo,"error":type(exc).__name__})
    return result

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] != "--external-zone": raise SystemExit("Run only in approved external zone: --external-zone")
    data = collect()
    Path("releases.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    raise SystemExit(1 if data["errors"] else 0)
