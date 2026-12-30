# Development roadmap
| Phase | Scope | Exit condition |
|---|---|---|
| 1 | Auth/Keycloak users, API, single GPU queue, offline snapshot | Real IdP integration in test, A/B users, security and timeout tests |
| 2 | PostgreSQL RLS sessions, SSE streaming, cancellation, desktop Tauri | Client login and isolated history, four OS build targets tested |
| 3 | Public collector, exact Kubespray tag YAML/version matrix, reports | Reproducible evidence with dates, support vs default distinction |
| 4 | Plugin Broker, registry, Valkey, admin UX | Per-tool authz, signed packages, distributed queue fairness |
| 5 | Secure DMZ search, DLP, approval, RAG/knowledge | Red-team tests before internet activation; strict air-gap unchanged |
| 6 | Helm, SBOM, offline packages, monitoring, backup | Reinstall without internet, security sign-off |
No automatic real cluster deployment or external data transmission. Each phase: design → tests → implementation → review → change log. Baseline API does not implement persistent chat or OpenAI-compatible completions yet.
