# AutoMonetizeSuite — Phase 1 increment

Isolated Python control plane. Existing JavaScript app is unchanged and is not certified.
PostgreSQL is the durable queue; workers claim rows with FOR UPDATE SKIP LOCKED.
The trusted text-service blueprint is generated, tested and delivered as a Git bundle.
The verified state means local blueprint health/OpenAPI/auth and Git packaging, not an LLM inference or deployment.
The generated service requires an explicitly approved HTTPS LLM endpoint, key and model; no automatic paid route.
No arbitrary generated code execution, live payments or cloud provisioning.

Set DATABASE_URL (PostgreSQL), POSTGRES_PASSWORD and CONTROL_TOKEN (random >=32 characters) externally; never commit them.
Run docker compose up --build in this directory. API binds loopback only.
Run pytest -q test_pipeline.py against an isolated real PostgreSQL database.
Control token is operator-only; tenant JWT/keys and tenant isolation are Phase 3 gates.
Production Helm/Kubernetes, scheduler, full LLM swarm, repair loop, and real deployment remain Phase 1 blockers.
Do not expose this service publicly or merge based on blueprint verification alone.
