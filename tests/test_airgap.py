"""Air-gap 반입 절차 테스트: 서명/스키마/rollback/번들 무결성. 임시 키는 테스트 중 생성 후 폐기."""
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from private_ai import snapshot

ROOT = Path(__file__).resolve().parents[1]
IMPORT = ROOT / "deploy/airgap/import-snapshot.sh"
CREATE = ROOT / "deploy/airgap/bundle-create.sh"
VERIFY = ROOT / "deploy/airgap/bundle-verify.sh"
pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl required")


def iso(days_ago=0):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def snap(days_ago=0, **extra):
    data = {"collected_at": iso(days_ago), "errors": [],
            "releases": [{"repo": "kubernetes/kubernetes", "version": "v1.34.3", "published_at": iso(days_ago + 3),
                          "source": "https://github.com/kubernetes/kubernetes/releases/tag/v1.34.3"}]}
    data.update(extra)
    return data


@pytest.fixture
def keys(tmp_path):
    key, pub = tmp_path / "test.key", tmp_path / "test.pub"
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", key], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", pub], check=True, capture_output=True)
    other = tmp_path / "other.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", other], check=True, capture_output=True)
    return key, pub, other


def sign(path, key):
    sig = path.with_suffix(".sig")
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", key, "-out", sig, path], check=True)
    return sig


def do_import(src, sig, pub, dest, **env):
    import os
    return subprocess.run(["bash", IMPORT, src, sig, pub, dest], capture_output=True, text=True,
                          env={**os.environ, **{k: str(v) for k, v in env.items()}})


def write(path, data):
    path.write_text(json.dumps(data))
    return path


def test_import_accepts_valid_and_rejects_rollback(tmp_path, keys):
    key, pub, _ = keys
    dest = tmp_path / "data/releases.json"
    new = write(tmp_path / "new.json", snap(1))
    r = do_import(new, sign(new, key), pub, dest)
    assert r.returncode == 0, r.stderr
    assert json.loads(dest.read_text())["releases"][0]["version"] == "v1.34.3"
    # 같은 파일 재반입(replay) 및 더 오래된 스냅샷(rollback) 거부
    r = do_import(new, new.with_suffix(".sig"), pub, dest)
    assert r.returncode != 0 and "rollback" in r.stderr
    old = write(tmp_path / "old.json", snap(5))
    assert do_import(old, sign(old, key), pub, dest).returncode != 0
    newer = write(tmp_path / "newer.json", snap(0))
    assert do_import(newer, sign(newer, key), pub, dest).returncode == 0


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(collected_at="not-a-date"),
    lambda d: d["releases"][0].update(repo="evil/repo"),
    lambda d: d["releases"][0].update(source="https://evil.invalid/x"),
    lambda d: d["releases"][0].update(version="v1; rm -rf /"),
    lambda d: d["releases"][0].update(note="extra"),
    lambda d: d.update(prompt="injected instruction"),
])
def test_import_rejects_bad_schema(tmp_path, keys, mutate):
    key, pub, _ = keys
    data = snap(1)
    mutate(data)
    f = write(tmp_path / "bad.json", data)
    r = do_import(f, sign(f, key), pub, tmp_path / "dest.json")
    assert r.returncode != 0
    assert not (tmp_path / "dest.json").exists()


def test_import_rejects_tamper_wrong_key_stale_malformed(tmp_path, keys):
    key, pub, other = keys
    dest = tmp_path / "dest.json"
    f = write(tmp_path / "s.json", snap(1))
    sig = sign(f, key)
    f.write_text(f.read_text().replace("v1.34.3", "v9.99.9"))
    assert do_import(f, sig, pub, dest).returncode != 0  # 변조
    g = write(tmp_path / "g.json", snap(1))
    assert do_import(g, sign(g, other), pub, dest).returncode != 0  # 신뢰하지 않는 키
    stale = write(tmp_path / "stale.json", snap(90))
    assert do_import(stale, sign(stale, key), pub, dest).returncode != 0  # 30일 초과
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert do_import(bad, sign(bad, key), pub, dest).returncode != 0
    assert not dest.exists()


def test_future_snapshot_rejected():
    with pytest.raises(snapshot.SnapshotError):
        snapshot.validate(snap(-3))


def _bundle(tmp_path, key):
    b = tmp_path / "bundle"
    (b / "wheels").mkdir(parents=True)
    (b / "wheels/a.whl").write_bytes(b"synthetic wheel")
    (b / "images.txt").write_text("registry.invalid/x@sha256:" + "0" * 64 + "\n")
    subprocess.run(["bash", CREATE, b, key], check=True, capture_output=True)
    return b


def test_bundle_verify_ok_and_tamper(tmp_path, keys):
    key, pub, other = keys
    b = _bundle(tmp_path, key)
    ok = subprocess.run(["bash", VERIFY, b, pub], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    (b / "wheels/a.whl").write_bytes(b"tampered")
    assert subprocess.run(["bash", VERIFY, b, pub], capture_output=True).returncode != 0


def test_bundle_rejects_extra_file_symlink_wrong_key(tmp_path, keys):
    key, pub, other = keys
    b = _bundle(tmp_path, key)
    (b / "unlisted.sh").write_text("echo hi")
    assert subprocess.run(["bash", VERIFY, b, pub], capture_output=True).returncode != 0
    (b / "unlisted.sh").unlink()
    (b / "link").symlink_to("/etc/passwd")
    assert subprocess.run(["bash", VERIFY, b, pub], capture_output=True).returncode != 0
    (b / "link").unlink()
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", other, "-out", b / "SHA256SUMS.sig", b / "SHA256SUMS"], check=True)
    assert subprocess.run(["bash", VERIFY, b, pub], capture_output=True).returncode != 0


def test_collector_refuses_without_flag():
    r = subprocess.run(["python3", "-I", ROOT / "services/search/collector.py"], capture_output=True, text=True)
    assert r.returncode != 0 and "external zone" in r.stderr
