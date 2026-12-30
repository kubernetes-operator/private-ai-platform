-- Phase 2 세션 스키마 (RLS). 설계: docs/08-session-isolation.md. 000_init_roles.sh에서 pai_owner로 실행.
-- 소유자 역할(pai_owner)이 스키마를 소유하고, 런타임 역할(pai_app)은 RLS 강제 대상이다.
-- 역할 생성/비밀번호 설정은 DB 관리자가 별도로 수행한다(이 파일에 비밀값 없음).
CREATE SCHEMA IF NOT EXISTS pai;

CREATE TABLE pai.sessions (
  id          uuid PRIMARY KEY,
  owner_sub   text NOT NULL CHECK (length(owner_sub) BETWEEN 1 AND 255),
  title       text NOT NULL DEFAULT '' CHECK (length(title) <= 80),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON pai.sessions (owner_sub, updated_at DESC);

CREATE TABLE pai.messages (
  id          bigserial PRIMARY KEY,
  session_id  uuid NOT NULL REFERENCES pai.sessions(id) ON DELETE CASCADE,
  owner_sub   text NOT NULL,
  role        text NOT NULL CHECK (role IN ('user','assistant')),
  content     text NOT NULL CHECK (length(content) <= 16000),
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON pai.messages (session_id, id);

ALTER TABLE pai.sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE pai.sessions FORCE ROW LEVEL SECURITY;
ALTER TABLE pai.messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE pai.messages FORCE ROW LEVEL SECURITY;

-- current_setting(..., true): 미설정이면 NULL → 어떤 행도 일치하지 않음(fail-closed)
CREATE POLICY sessions_owner ON pai.sessions
  USING (owner_sub = current_setting('pai.sub', true))
  WITH CHECK (owner_sub = current_setting('pai.sub', true));
CREATE POLICY messages_owner ON pai.messages
  USING (owner_sub = current_setting('pai.sub', true))
  WITH CHECK (owner_sub = current_setting('pai.sub', true)
              AND EXISTS (SELECT 1 FROM pai.sessions s WHERE s.id = session_id
                          AND s.owner_sub = current_setting('pai.sub', true)));

REVOKE ALL ON ALL TABLES IN SCHEMA pai FROM PUBLIC;
GRANT USAGE ON SCHEMA pai TO pai_app;
GRANT SELECT, INSERT, UPDATE (title, updated_at), DELETE ON pai.sessions TO pai_app;
GRANT SELECT, INSERT, DELETE ON pai.messages TO pai_app;
GRANT USAGE ON SEQUENCE pai.messages_id_seq TO pai_app;
-- 런타임 사용 예: BEGIN; SET LOCAL pai.sub = $1; ...; COMMIT;
