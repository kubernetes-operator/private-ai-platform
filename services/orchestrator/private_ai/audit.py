"""Metadata-only audit log.

원칙: prompt/answer 본문, access token, 비밀번호는 절대 기록하지 않는다.
subject는 원문 대신 HMAC 가명(pseudonym)으로 기록한다. AI_AUDIT_SALT가 없으면
프로세스 시작 시 임의 값을 사용하므로 재시작 간 상관관계가 끊긴다(안전 측 기본값).
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import time

audit_log = logging.getLogger("private_ai.audit")
_salt = (os.getenv("AI_AUDIT_SALT") or secrets.token_hex(16)).encode()

# 허용된 필드만 기록한다. 그 외 키는 버린다(실수로 본문이 들어가는 것을 방지).
ALLOWED_FIELDS = {
    "request_id", "job_id", "session_id", "route", "mode", "status", "reason",
    "queue_ms", "infer_ms", "prompt_chars", "answer_chars", "queue_depth", "done_reason",
    "search_results", "redacted",
}


def pseudonym(sub: str) -> str:
    return hmac.new(_salt, sub.encode(), hashlib.sha256).hexdigest()[:16]


def audit(event: str, sub: str | None = None, **fields):
    record = {"ts": round(time.time(), 3), "event": event}
    if sub is not None:
        record["subject"] = pseudonym(sub)
    for key, value in fields.items():
        if key in ALLOWED_FIELDS and (value is None or isinstance(value, (int, float, str, bool))):
            if isinstance(value, str) and len(value) > 64:
                value = value[:64]
            record[key] = value
    audit_log.info(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
