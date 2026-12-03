# Incident Response Runbook

## 🚨 Alert: FlaskPodCrashLooping
**Severity:** Critical
**Description:** The Flask dashboard pods are restarting repeatedly and the app is likely down.

### Immediate Triage Steps:
1. **Check Pod Status:**
   `kubectl get pods -n flask`
2. **Check Pod Logs (look for Python Tracebacks or DB connection errors):**
   `kubectl logs -n flask deploy/flask-app --previous`
3. **Check if Database Secret exists:**
   `kubectl get externalsecret -n flask`
4. **Check ArgoCD Sync Status:**
   `kubectl get applications -n argocd flask`

### Common Causes:
*   **Database Connection Lost:** Cloud SQL instance is down or password changed. Check ESO sync status.
*   **Out of Memory (OOMKilled):** Check Grafana for memory spikes.
*   **Bad Image:** A bad CI build was deployed. Roll back by reverting the Git commit in the GitOps repo.

## Flask crashloop

1. `kubectl -n flask get pods` and `kubectl -n flask logs deploy/flask-app --previous`.
2. Check the `flask-db-secret` ExternalSecret and Cloud SQL connectivity.
3. If the pod is OOMKilled, raise the memory limit only after checking the
   dashboard memory trend.
4. Roll back the image tag in Git if the crash started with a deploy.

## Storefront overview

The `storefront-backend` namespace runs the API, eight long-running workers,
a cleanup CronJob, PgBouncer, and two Redis servers. ArgoCD owns the namespace
through the `apps/*` ApplicationSet; do not edit resources by hand.

| Object | Purpose |
| --- | --- |
| `deploy/storefront-api` | Public HTTP API, 3+ replicas behind `storefront-api` Service and TLS Ingress. |
| `deploy/storefront-worker-*` | Relay, email, eTIMS, retry, datasync, loader, reaper, reconciler roles. |
| `cronjob/storefront-cleanup` | Bounded retention cleanup at 02:00 UTC. |
| `deploy/pgbouncer` | Transaction pooling in front of Cloud SQL. |
| `deploy/redis-cache` | Evictable catalog/session cache (`allkeys-lru`). |
| `statefulset/redis-streams` | Durable event streams (`noeviction`, AOF everysec). |
| `job/storefront-migrate` | ArgoCD PreSync migration hook using a direct DSN. |

First checks:

```bash
kubectl -n storefront-backend get pods,deploy,sts,cronjob
kubectl -n storefront-backend get externalsecret storefront-secrets
argocd app get storefront-backend
```

## Storefront availability

1. Confirm the Ingress and Service have endpoints:
   `kubectl -n storefront-backend get endpoints storefront-api`.
2. Check 5xx by route in the **Storefront HTTP RED** dashboard.
3. If only one route fails, inspect the handler logs; if every route fails,
   check PgBouncer, Redis, and the database before restarting the API.
4. A rolling restart is safe: `kubectl -n storefront-backend rollout restart deploy/storefront-api`.

## Storefront latency

1. Compare p95 by route; a single slow route usually means a database plan
   regression or an external provider timeout.
2. Check `db_pool_acquire_wait_seconds` and PgBouncer logs.
3. Check Redis latency and evictions in the queue dashboard.
4. Scale the API with `kubectl -n storefront-backend scale deploy/storefront-api --replicas=5`
   only after confirming the database is not the bottleneck.

## Checkout errors

1. Break down `checkout_total` by `result` in the checkout dashboard.
2. `oversell` means inventory was reserved concurrently; confirm the stock
   movement rows before replaying the order.
3. `payment` means the provider rejected the initiation; follow the provider
   runbook and do not retry blindly.
4. `db` means the transaction failed; check the outbox and PgBouncer first.

## DB saturation

Pool sizing inequality:

```
pods × MaxConns ≤ PgBouncer pool ≤ Cloud SQL max_connections − reserved
```

1. `DBConnectionsHigh` means the application pool is above 80% of its max.
2. Check PgBouncer `SHOW POOLS` and `SHOW STATS` from a debug pod.
3. Do not raise `MaxConns` without checking the Cloud SQL connection limit and
   the number of API/worker replicas.
4. `DBPoolAcquireSaturated` means requests wait for a connection; reduce
   replica count or find the long-running query before scaling up.

## Redis memory

1. `RedisMemoryHigh` is per pod. `redis-cache` may evict; `redis-streams` must
   not, because eviction loses pending events.
2. Inspect `redis_memory_used_bytes` and `redis_evicted_keys_total`.
3. If `redis-streams` is near the limit, drain consumers and expand the PVC;
   never raise `maxmemory` above the node allocatable memory.
4. Redis loss procedure: stop producers, restore the AOF/PVC, then replay the
   outbox. See the app `docs/runbooks/dlq-replay.md`.

## Retention

1. `RetentionStale` means no successful cleanup in 36 hours; check the
   `storefront-cleanup` CronJob and its last Job logs.
2. `RetentionFailed` names the table. A failed batch is safe to re-run; the
   deletes are bounded and idempotent.
3. Never delete unpublished outbox rows, unloaded `analytics_events`, or open
   tax invoices to clear a backlog. Fix the consumer instead.

## Supply chain

1. CI builds, generates a CycloneDX SBOM, signs the digest with cosign
   keyless, verifies it, and bumps every storefront image to the digest.
2. Kyverno `verify-storefront-images` requires a signature from
   `benkivuva/storefront-backend/.github/workflows/ci.yml@refs/heads/main` and
   a CycloneDX attestation.
3. If admission blocks a legitimate release, verify the digest and signature:
   `cosign verify --certificate-identity ... --certificate-oidc-issuer https://token.actions.githubusercontent.com <image>@sha256:...`
4. Break-glass: temporarily set the policy to `Audit`, deploy the verified
   digest, then restore `Enforce`. Record the incident and the digest used.
5. The registry credential Secret `kyverno-registry-creds` lives in the
   `kyverno` namespace; rotate it with the Artifact Registry reader key.

## Secret rotation

1. Paystack and Daraja: add the new key in Secret Manager, wait for ESO to
   refresh (or `kubectl -n storefront-backend annotate externalsecret
   storefront-secrets force-sync=$(date +%s) --overwrite`), restart the API and
   affected workers, then revoke the old key at the provider.
2. JWT: add the new key to `JWT_PREVIOUS_KEYS`, bump `JWT_SIGNING_KID`, roll
   the API, and remove the old key after the refresh-token window.
3. Database: rotate the Cloud SQL user password, update
   `storefront-pgbouncer-db-password` and `storefront-db-url`, restart
   PgBouncer, then the API and workers.
4. Redis: enabling auth requires updating `REDIS_CACHE_URL` /
   `REDIS_STREAMS_URL` and the Redis command line together; do not roll one
   side alone.

## Data subject requests

1. Verify the requester's identity and any legal hold before exporting or
   anonymising. Follow the app `docs/runbooks/data-subject-requests.md`.
2. Export returns only the allowlisted profile, address, order, payment,
   refund, and tax-invoice references.
3. Anonymisation is idempotent and preserves financial and tax records. It
   revokes credentials and writes one audit row without PII.
4. Record the ticket, actor, target user id, and timestamp in the compliance
   log.

## Deploy

1. Merge the signed digest bump in `retail-platform-gitops`.
2. ArgoCD runs the `storefront-migrate` PreSync hook, then rolls the API and
   workers. `maxUnavailable: 0` keeps the API available.
3. Watch `kubectl -n storefront-backend rollout status deploy/storefront-api`
   and the worker rollouts.
4. Roll back by reverting the digest commit; the migration is forward-only, so
   use the documented down migration only with SRE approval.

## Postgres

1. Cloud SQL is private-IP only; connect from a pod in the VPC or through
   PgBouncer. Direct access is for migrations and break-glass.
2. Check `pg_stat_activity` for long transactions and lock waits.
3. PITR is enabled in prod; dev has no PITR and is disposable.
4. Never point application traffic at the direct Cloud SQL DSN; transaction
   pooling is required for connection stability.

## Stuck outbox

1. `OutboxBacklogCritical` means the relay has not drained for 5 minutes.
2. Check `storefront-worker-relay` logs and Redis streams connectivity.
3. Confirm the relay Deployment has 2 ready replicas and no NetworkPolicy
   blocks Redis `6379`.
4. If the DLQ is non-empty, follow the app `docs/runbooks/dlq-replay.md`.

## Orphaned payments

1. `PaymentReconciliationDrift` means a captured payment has no order.
2. Identify the provider reference and the expected order id in the
   reconciliation report.
3. Do not auto-refund until the provider confirms capture; `ORPHAN_AUTO_REFUND`
   stays false unless Finance approves.
4. Record the resolution against the payment and the support ticket.

## Alert index

| Alert | Runbook |
| --- | --- |
| StorefrontAvailabilityBurnRate | [Storefront availability](#storefront-availability) |
| StorefrontLatencyHigh | [Storefront latency](#storefront-latency) |
| CheckoutErrorRateHigh | [Checkout errors](#checkout-errors) |
| OutboxBacklog / OutboxBacklogCritical | [Stuck outbox](#stuck-outbox) and app `outbox-backlog.md` |
| DeadLetterQueueNotEmpty / StreamPendingHigh | app `dlq-replay.md` |
| CacheHitRatioLow / CacheDown | app `cache.md` |
| ETims* | app `etims.md` |
| DataSync* | app `datasync.md` |
| Analytics* | app `analytics.md` |
| Payment* / Refund* | app `payments.md`, `reconciliation.md`, `refunds.md` |
| DBConnectionsHigh / DBPoolAcquireSaturated | [DB saturation](#db-saturation) |
| RedisMemoryHigh | [Redis memory](#redis-memory) |
| RetentionStale / RetentionNeverSucceeded / RetentionFailed | [Retention](#retention) |
| UnsignedImageRejected | [Supply chain](#supply-chain) |
