-- 삭제 계정/만료 데이터 정리 전용 권한 (pai_owner로 실행). 역할 pai_purger는 000_init_roles.sh 또는 마이그레이션에서 생성.
-- pai_purger: 대화 내용(title, messages.content)을 읽을 수 없고, owner_sub/updated_at 조회와 session 삭제만 가능.
-- messages는 FK ON DELETE CASCADE로 함께 삭제된다(참조 무결성 동작은 RLS를 적용받지 않음 → 테스트로 확인).
GRANT USAGE ON SCHEMA pai TO pai_purger;
GRANT SELECT (id, owner_sub, updated_at) ON pai.sessions TO pai_purger;
GRANT DELETE ON pai.sessions TO pai_purger;
DROP POLICY IF EXISTS purger_select ON pai.sessions;
DROP POLICY IF EXISTS purger_delete ON pai.sessions;
CREATE POLICY purger_select ON pai.sessions FOR SELECT TO pai_purger USING (true);
CREATE POLICY purger_delete ON pai.sessions FOR DELETE TO pai_purger USING (true);
