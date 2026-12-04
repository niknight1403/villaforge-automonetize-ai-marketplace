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

## Network deployment acceptance

Run `python smoke_deployment.py` from platform with a reachable isolated PostgreSQL and Docker daemon. The test starts the actual HTTP API and worker, submits a job, fetches and clones the Git bundle, builds its image, starts a hardened container on loopback, and tests health, OpenAPI and authentication. Without a configured model the authorized inference must return 503; this is explicitly NOT a live model pass.

For live inference set RUN_LIVE_LLM=1 and inject APPROVED_LLM_URL, APPROVED_LLM_KEY and APPROVED_LLM_MODEL through the environment for an owner-approved free route. Never pass secrets as command-line values or commit them. The test makes one bounded inference and fails on missing configuration, HTTP errors or empty output. This does not deploy to production or verify Kubernetes.

## Swarm and scheduler increment
Planner mode defaults to deterministic blueprint generation. Set SWARM_PLANNER_MODE=live and inject an approved HTTPS model endpoint, model name and key into the worker for real model planning. The response is validated as data and cannot execute arbitrary code. Missing or invalid live responses fail closed with bounded retry/backoff. Architecture and build roles remain trusted deterministic code; growth/pricing and autonomous code repair remain unimplemented.
Operator-only POST /schedules creates a bounded recurrence (60 seconds minimum, up to 100 runs); GET and DELETE inspect and cancel. Scheduler workers claim due rows atomically. Missed intervals are coalesced rather than replayed. Cancellation does not cancel already queued villas.

## Kubernetes acceptance
The Helm chart deploys two API and two worker replicas plus a scheduler, a migration hook and an internal ClusterIP. Supply an existing PostgreSQL database and Kubernetes Secret with DATABASE_URL and CONTROL_TOKEN; if live planning is enabled, include the approved LLM configuration. No secret values belong in Helm values or Git.
The CI script k8s_smoke.py targets only the disposable kind-automonetize-ci context. It installs the chart, creates a villa via HTTP, downloads its Git bundle, builds its image, deploys it as a Kubernetes workload, and checks its HTTP endpoints. PostgreSQL in this test is disposable. Production still requires persistent backed-up PostgreSQL, trusted registry images, network policies, TLS/auth integration, operational monitoring and explicit deployment approval. This test is not a live model inference or production release.

## Mandatory local model CI gate
CI downloads Qwen2.5 1.5B into a temporary Ollama container on the runner. Only explicitly enabled loopback HTTP inference is permitted without a remote HTTPS provider credential. The generated villa binds loopback during this test. Both validated model planning and nonempty generated-service inference are mandatory; missing model, malformed plan or unavailable inference fails CI. The model tag is not an immutable digest; this is a CPU-based CI acceptance route, not a production model SLA or external Free Route Hunter integration.
Before executing any stored generated source, the worker reconstructs it from the trusted blueprint; discrepancies are repaired and audited. This is bounded template recovery, not autonomous arbitrary-code debugging.

## Growth / pricing advisor
The authenticated pricing-proposals endpoint for verified villas accepts historical operator-supplied cost, traffic and conversion observations, fee assumptions, target margin and price cap. All money is integer USD cents; rates are basis points. A deterministic calculation allocates costs to the included request bundle and computes a conservative price floor. If the floor exceeds the cap, the result is margin_infeasible, not an automatic price change. Observations and proposals are persisted and repeated observation IDs are idempotent. No Stripe requests, revenue assertions, or published prices result from this endpoint. Source references are operator attestations, not independently verified telemetry. Automated collection of actual billed usage and conversion, pricing experiments and publication remain later-phase requirements.

## Reusable Villa releases
The reusable helm/villa chart accepts an image and existing runtime Secret; the workload is non-root, internal-only, resource-limited, and has readiness and liveness probes. For production use a trusted registry image pinned to a digest and namespace-scoped secrets. The provision_villa.py operator tool is intentionally restricted to the disposable kind CI cluster and its loopback control-plane port. It downloads only a verified artifact, bounds its size, checks its commit, builds and loads the image, and installs/upgrades a Helm release with atomic rollback on failure. CI exercises this same provisioner. It is not a production deployment controller and the control plane has no Kubernetes administrative permissions. Never expose this operator API publicly.

## Owner-approved production release tool
release_villa.py is an operator-only deployer for an existing, separately approved production namespace. It accepts a prebuilt trusted registry image pinned to a SHA-256 digest. It does not publish images, provision a cluster, or establish image provenance; the operator must verify the image was built from an accepted Villa artifact. Use a scoped kubeconfig, a preexisting runtime Secret, a token matching the Villa's VILLA_TOKEN, and a preapproved free HTTPS model route. Run releases serially for each namespace/release; do not run concurrent Helm upgrades. No secrets on command lines.
Set ALLOW_VILLA_RELEASE=1, APPROVED_KUBE_CONTEXT, APPROVED_KUBE_NAMESPACE, APPROVED_IMAGE_PREFIX (ending in slash), and VILLA_TOKEN in a trusted environment. Invoke:
    python release_villa.py --context CONTEXT --namespace NAMESPACE --release RELEASE --secret SECRET_NAME --image REGISTRY/IMAGE@sha256:DIGEST
The script rejects unapproved targets, installs/upgrades atomically, checks rollout, health, OpenAPI, unauthorized access and a real authenticated inference over loopback port-forward. If post-rollout acceptance fails it restores the prior Helm revision or uninstalls the newly created release. Rollback failure is fatal and requires intervention. A live production cluster, registry and runtime route are not supplied by CI. Unit tests cover configuration guards only; actual production deployment and rollback are unverified. The current CI chart smoke exercises the separate disposable cluster path.

## Real rollback acceptance
The disposable Kubernetes acceptance now calls the same internal rollout/rollback routine as the production entry point. It changes a test Villa's runtime Secret to a different token, requires the real HTTP acceptance to fail with 401, and verifies that the Helm history contains a rollback revision, the prior Secret reference is restored, and the previous service responds over HTTP. The expected 503 after rollback confirms the prior token is accepted but no model route is configured in this Kubernetes test. This is a real test-cluster rollback, not a production rollout or live model test in Kubernetes. The production entry point still requires explicit approval, scoped credentials, a digest-pinned image with independently verified provenance and a configured real model route.

## Phase 2 billing increment (test mode only)
Set BILLING_TEST_ENABLED=1 and inject STRIPE_SECRET_KEY (test key), STRIPE_WEBHOOK_SECRET, STRIPE_PRO_PRICE_ID (existing recurring test price), and BILLING_RETURN_URL (approved HTTPS URL). The application refuses live keys and live webhook events. Operator bearer authentication guards checkout, portal, account status and usage; webhook authentication is a timestamped HMAC over the raw body. A successful checkout redirect is not an entitlement; the signed webhook retrieves the current Stripe subscription and checks its customer, tenant and configured price. Event deduplication and quota consumption are transactional in PostgreSQL. Quotas are 100 free or 10,000 test-pro units per UTC calendar month, not Stripe invoice periods. Usage is an operator-submitted reservation ledger, not verified token consumption or Stripe metered invoicing. Tenant-facing paywall enforcement, automated metering, cancellation/re-subscription lifecycle, stale subscription reconciliation, actual checkout/payment/webhook/portal tests with Stripe test credentials, production mode and dunning operations remain outstanding. Do not publicly expose operator endpoints. No Stripe resources are created by ordinary CI. The Phase 1 production cluster gate remains open; this branch is a stacked draft, not a phase release.
