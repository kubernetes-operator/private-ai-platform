"""사용자별 대화 Session 저장소 (Phase 1: 비영속 in-memory).

격리 규칙
- owner는 항상 서버가 검증한 OIDC subject(Principal.sub)이며 클라이언트 입력을 받지 않는다.
- 모든 조회/수정/삭제는 (owner, session_id) 쌍으로만 수행한다. 타인 소유 session은
  존재 여부를 노출하지 않도록 404와 동일하게 처리한다(IDOR/열거 방지).
- 관리자 역할도 타 사용자 session에 접근하는 API가 없다.
- 프로세스 재시작 시 데이터는 사라진다. Phase 2에서 PostgreSQL RLS 저장소로 교체하며
  같은 인터페이스(SessionStore)를 유지한다. 설계: docs/08-session-isolation.md
"""
import time
import uuid
from dataclasses import dataclass, field


class NotFound(Exception):
    pass


class LimitExceeded(Exception):
    pass


@dataclass
class Message:
    role: str
    content: str
    created_at: float


@dataclass
class Session:
    id: str
    owner: str
    title: str
    created_at: float
    updated_at: float
    messages: list[Message] = field(default_factory=list)

    def summary(self):
        return {"id": self.id, "title": self.title, "created_at": int(self.created_at),
                "updated_at": int(self.updated_at), "message_count": len(self.messages)}

    def detail(self):
        return {**self.summary(), "messages": [
            {"role": m.role, "content": m.content, "created_at": int(m.created_at)} for m in self.messages]}


class SessionStore:
    def __init__(self, max_sessions=20, max_messages=40, ttl_seconds=86400, clock=time.time):
        self.max_sessions = max_sessions
        self.max_messages = max_messages
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._by_owner: dict[str, dict[str, Session]] = {}

    def _expire(self, owner):
        now = self.clock()
        sessions = self._by_owner.get(owner, {})
        for sid in [sid for sid, s in sessions.items() if now - s.updated_at > self.ttl_seconds]:
            del sessions[sid]
        return sessions

    def create(self, owner: str, title: str = "") -> Session:
        if not owner:
            raise ValueError("owner required")
        sessions = self._expire(owner)
        if len(sessions) >= self.max_sessions:
            raise LimitExceeded("session limit")
        now = self.clock()
        s = Session(id=str(uuid.uuid4()), owner=owner, title=title[:80], created_at=now, updated_at=now)
        self._by_owner.setdefault(owner, {})[s.id] = s
        return s

    def list(self, owner: str) -> list[Session]:
        return sorted(self._expire(owner).values(), key=lambda s: s.updated_at, reverse=True)

    def get(self, owner: str, session_id: str) -> Session:
        # owner 별 dict에서만 찾으므로 타 사용자의 id는 구조적으로 조회 불가
        s = self._expire(owner).get(session_id)
        if s is None or s.owner != owner:
            raise NotFound()
        return s

    def delete(self, owner: str, session_id: str):
        self.get(owner, session_id)
        del self._by_owner[owner][session_id]

    def delete_all(self, owner: str) -> int:
        return len(self._by_owner.pop(owner, {}))

    def append_exchange(self, owner: str, session_id: str, question: str, answer: str):
        s = self.get(owner, session_id)
        if len(s.messages) + 2 > self.max_messages:
            raise LimitExceeded("message limit")
        now = self.clock()
        s.messages += [Message("user", question, now), Message("assistant", answer, now)]
        if not s.title:
            s.title = question[:80]
        s.updated_at = now

    def history(self, owner: str, session_id: str, max_chars: int) -> list[dict]:
        """모델 context에 넣을 최근 대화. 최신부터 max_chars 이내만 포함."""
        s = self.get(owner, session_id)
        # user/assistant 쌍 단위로 잘라 질문 없는 답변만 남는 경우를 피한다.
        picked, used = [], 0
        msgs = s.messages
        for i in range(len(msgs) - 2, -1, -2):
            pair = msgs[i:i + 2]
            size = sum(len(m.content) for m in pair)
            if used + size > max_chars:
                break
            picked[:0] = [{"role": m.role, "content": m.content} for m in pair]
            used += size
        return picked
