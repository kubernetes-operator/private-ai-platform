# Architecture
```mermaid
flowchart TB
  U[Desktop / CLI] --> G[Internal TLS Gateway]
  U --> I[Keycloak OIDC]
  G --> A[Orchestrator / single GPU queue]
  A --> I
  A --> L[Existing Ollama / Gemma 4 / RTX 4060]
  A --> P[Offline snapshot / future Plugin Broker]
  A -. future .-> D[PostgreSQL / Valkey]
  subgraph External_zone
    S[Fixed public source collector] --> X[Review and sign package]
  end
  X -. approved offline transfer .-> P
```
Mode A no network bridge; Mode B separate DMZ search after security approval; Mode C development only, still no cloud inference by default. Search API must not accept full prompt. No external search implementation in starter. Existing Ollama remains in place, only approved internal endpoint. Single process queue (one per user, one inference), no horizontal scaling until distributed lease and queue implemented. Public cache may be shared, private context must not be shared. No server history yet; future subject-based session storage with PostgreSQL RLS plus object-level auth and tenant-aware cache.
