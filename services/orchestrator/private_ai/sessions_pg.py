"""PostgreSQL RLS 기반 Session 저장소 (Phase 2). SessionStore와 같은 인터페이스.

격리는 두 겹이다.
1) 애플리케이션: 모든 쿼리에 owner_sub = 검증된 subject 조건.
2) DB RLS: 트랜잭션마다 `set_config('pai.sub', sub, true)`(= SET LOCAL). 런타임 역할 pai_app은
   테이블 소유자가 아니고 BYPASSRLS가 없으며 테이블은 FORCE RLS. 미설정 시 0행(fail-closed).

접속 정보는 libpq 표준 환경 변수(PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD, PGSSLMODE,
PGSSLROOTCERT)로만 받는다. 비밀번호는 코드/설정 파일/로그에 남기지 않는다.
"""
import time
import uuid

from psycopg_pool import ConnectionPool

from .sessions import LimitExceeded, Message, NotFound, Session


class PgSessionStore:
    def __init__(self, conninfo="", max_sessions=20, max_messages=40, ttl_seconds=86400, pool=None):
        self.max_sessions = max_sessions
        self.max_messages = max_messages
        self.ttl_seconds = ttl_seconds
        self.pool = pool or ConnectionPool(conninfo, min_size=1, max_size=4, open=True, timeout=5,
                                           kwargs={"application_name": "private-ai-orchestrator",
                                                   # autocommit: transaction()이 항상 최상위 BEGIN/COMMIT이 되어
                                                   # SET LOCAL(pai.sub)이 트랜잭션 종료와 함께 확실히 해제된다.
                                                   "autocommit": True})

    # 모든 작업은 owner로 RLS 컨텍스트를 고정한 하나의 트랜잭션에서 수행한다.
    def _tx(self, owner):
        if not owner:
            raise ValueError("owner required")
        return _Tx(self.pool, owner)

    def _expire(self, cur, owner):
        cur.execute("DELETE FROM pai.sessions WHERE owner_sub = %s AND updated_at < now() - make_interval(secs => %s)",
                    (owner, self.ttl_seconds))

    @staticmethod
    def _row(owner, r, messages=None):
        s = Session(id=str(r[0]), owner=owner, title=r[1], created_at=r[2].timestamp(), updated_at=r[3].timestamp())
        if messages is not None:
            s.messages = messages
        return s

    def _count_messages(self, cur, sid):
        cur.execute("SELECT count(*) FROM pai.messages WHERE session_id = %s", (sid,))
        return cur.fetchone()[0]

    def create(self, owner, title=""):
        with self._tx(owner) as cur:
            self._expire(cur, owner)
            cur.execute("SELECT count(*) FROM pai.sessions WHERE owner_sub = %s", (owner,))
            if cur.fetchone()[0] >= self.max_sessions:
                raise LimitExceeded("session limit")
            cur.execute("INSERT INTO pai.sessions (id, owner_sub, title) VALUES (%s, %s, %s) "
                        "RETURNING id, title, created_at, updated_at", (uuid.uuid4(), owner, title[:80]))
            return self._row(owner, cur.fetchone(), [])

    def list(self, owner):
        with self._tx(owner) as cur:
            self._expire(cur, owner)
            cur.execute("SELECT s.id, s.title, s.created_at, s.updated_at, "
                        "(SELECT count(*) FROM pai.messages m WHERE m.session_id = s.id) "
                        "FROM pai.sessions s WHERE s.owner_sub = %s ORDER BY s.updated_at DESC", (owner,))
            out = []
            for r in cur.fetchall():
                s = self._row(owner, r)
                s.messages = [None] * r[4]  # summary()의 message_count용 자리표시
                out.append(s)
            return out

    def get(self, owner, session_id):
        try:
            sid = uuid.UUID(str(session_id))
        except ValueError:
            raise NotFound() from None
        with self._tx(owner) as cur:
            self._expire(cur, owner)
            cur.execute("SELECT id, title, created_at, updated_at FROM pai.sessions WHERE id = %s AND owner_sub = %s",
                        (sid, owner))
            r = cur.fetchone()
            if r is None:
                raise NotFound()
            cur.execute("SELECT role, content, created_at FROM pai.messages WHERE session_id = %s ORDER BY id", (sid,))
            msgs = [Message(m[0], m[1], m[2].timestamp()) for m in cur.fetchall()]
            return self._row(owner, r, msgs)

    def delete(self, owner, session_id):
        with self._tx(owner) as cur:
            cur.execute("DELETE FROM pai.sessions WHERE id = %s AND owner_sub = %s", (uuid.UUID(str(session_id)), owner))
            if cur.rowcount == 0:
                raise NotFound()

    def delete_all(self, owner):
        with self._tx(owner) as cur:
            cur.execute("DELETE FROM pai.sessions WHERE owner_sub = %s", (owner,))
            return cur.rowcount

    def append_exchange(self, owner, session_id, question, answer):
        sid = uuid.UUID(str(session_id))
        with self._tx(owner) as cur:
            cur.execute("SELECT title FROM pai.sessions WHERE id = %s AND owner_sub = %s FOR UPDATE", (sid, owner))
            r = cur.fetchone()
            if r is None:
                raise NotFound()
            if self._count_messages(cur, sid) + 2 > self.max_messages:
                raise LimitExceeded("message limit")
            cur.executemany("INSERT INTO pai.messages (session_id, owner_sub, role, content) VALUES (%s, %s, %s, %s)",
                            [(sid, owner, "user", question), (sid, owner, "assistant", answer)])
            cur.execute("UPDATE pai.sessions SET updated_at = now(), title = CASE WHEN title = '' THEN %s ELSE title END "
                        "WHERE id = %s", (question[:80], sid))

    def history(self, owner, session_id, max_chars):
        s = self.get(owner, session_id)
        picked, used, msgs = [], 0, s.messages
        for i in range(len(msgs) - 2, -1, -2):
            pair = msgs[i:i + 2]
            size = sum(len(m.content) for m in pair)
            if used + size > max_chars:
                break
            picked[:0] = [{"role": m.role, "content": m.content} for m in pair]
            used += size
        return picked

    def ping(self):
        with self.pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
        return True


class _Tx:
    def __init__(self, pool, owner):
        self.pool, self.owner = pool, owner

    def __enter__(self):
        self.cm = self.pool.connection()
        self.conn = self.cm.__enter__()
        self.tx = self.conn.transaction()
        self.tx.__enter__()
        self.cur = self.conn.cursor()
        # SET LOCAL 효과: 트랜잭션 종료 시 자동 해제 → pool 재사용 시 다른 사용자로 누출되지 않음
        self.cur.execute("SELECT set_config('pai.sub', %s, true)", (self.owner,))
        return self.cur

    def __exit__(self, *exc):
        try:
            self.cur.close()
            self.tx.__exit__(*exc)
        finally:
            self.cm.__exit__(*exc)
        return False


def wait_ready(store, seconds=30):
    deadline = time.monotonic() + seconds
    while True:
        try:
            return store.ping()
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
