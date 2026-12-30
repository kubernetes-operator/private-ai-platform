#!/usr/bin/env bash
# PostgreSQL 최초 초기화(docker-entrypoint-initdb.d) 전용. 슈퍼유저로 실행된다.
# 역할: pai_owner(NOLOGIN, 스키마 소유), pai_app(LOGIN, RLS 강제 대상, BYPASSRLS 없음)
# 비밀번호는 환경 변수 PAI_APP_PASSWORD / PAI_PURGER_PASSWORD(Kubernetes Secret)에서만 받으며 출력하지 않는다.
# pai_purger(정리 작업 전용)는 PAI_PURGER_PASSWORD가 없으면 NOLOGIN으로 만든다(나중에 마이그레이션으로 활성화).
set -euo pipefail
: "${PAI_APP_PASSWORD:?PAI_APP_PASSWORD required}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres -v app_pw="$PAI_APP_PASSWORD" <<'SQL'
CREATE ROLE pai_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
CREATE ROLE pai_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD :'app_pw';
CREATE ROLE pai_purger NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
CREATE DATABASE pai OWNER pai_owner;
REVOKE ALL ON DATABASE pai FROM PUBLIC;
GRANT CONNECT ON DATABASE pai TO pai_app;
GRANT CONNECT ON DATABASE pai TO pai_purger;
SQL
if [[ -n "${PAI_PURGER_PASSWORD:-}" ]]; then
  # psql 변수는 -c에서 치환되지 않으므로 표준 입력으로 전달
  psql -q -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres -v pw="$PAI_PURGER_PASSWORD" <<'SQL'
ALTER ROLE pai_purger LOGIN PASSWORD :'pw';
SQL
fi
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname pai <<'SQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SET ROLE pai_owner;
\i /docker-entrypoint-initdb.d/schema/001_sessions_rls.sql
\i /docker-entrypoint-initdb.d/schema/002_purger.sql
SQL
