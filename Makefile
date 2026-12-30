.PHONY: run test test-pg test-live lint-manifests
run:
	PYTHONPATH=services/orchestrator python -m private_ai.serve

test:
	PYTHONPATH=services/orchestrator python -m pytest -q tests --ignore=tests/integration

# PostgreSQL RLS 테스트만: 로컬 docker에 postgres:18.7 이미지 필요(없으면 skip)
test-pg:
	PYTHONPATH=services/orchestrator python -m pytest -q tests/pg

# 실제 Ollama 대상 opt-in 테스트: AI_LIVE_OLLAMA_URL=http://host:port make test-live
test-live:
	PYTHONPATH=services/orchestrator python -m pytest -q -s tests/integration

lint-manifests:
	kubectl kustomize deploy/kubernetes/base >/dev/null && { [ ! -d deploy/lab/out ] || kubectl kustomize deploy/lab/out >/dev/null; } && echo manifests-ok
