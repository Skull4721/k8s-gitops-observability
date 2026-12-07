# k8s-gitops-observability

[![CI](https://github.com/Skull4721/k8s-gitops-observability/actions/workflows/ci.yml/badge.svg)](https://github.com/Skull4721/k8s-gitops-observability/actions/workflows/ci.yml)

Runs my [Fleet DVIR](https://github.com/Skull4721/fleet-dvir) app (FastAPI + React + PostgreSQL) on Kubernetes the way a platform team would: a hardened Helm chart, GitOps with Argo CD, and Prometheus/Grafana monitoring with alerts that each link to a runbook. Everything can be run on a laptop with kind and Docker Desktop, and CI proves it on every push by deploying the real app into a throwaway cluster.

## The problem

Fleet DVIR works well with `docker compose up`, but that isn't how a company runs software. In production you need answers to questions compose doesn't ask:

- Who runs the database migration when three API pods start at the same time?
- What happens to traffic during a rollout, or when a node is drained for maintenance?
- If the API container is compromised, what else on the network can it reach?
- How does a change get from a pull request into the cluster, and who approves production?
- How do you know the app is broken before a driver calls to say so, and what do you do then?

This repo answers each of those with working configuration, tests, and documentation.

## What's in it

| Area | What it does |
| --- | --- |
| **Helm chart** (`charts/fleet-dvir`) | API and web Deployments, a PostgreSQL StatefulSet with a PVC (or an external database), a migration Job that runs as a Helm hook, Services, an Ingress with optional TLS, HPA, PodDisruptionBudgets, default-deny NetworkPolicies, and dev/prod values files. Values are validated by a JSON schema, so a typo fails `helm lint`. |
| **Hardening** | Every container runs as a numeric non-root user with a read-only root filesystem, no privilege escalation, all Linux capabilities dropped, a seccomp profile, and no ServiceAccount token. Every container has CPU/memory requests and a memory limit, and every long-running container has liveness and readiness probes. |
| **GitOps** (`gitops/`) | Argo CD app of apps: one root Application manages two AppProjects and four Applications. Dev syncs automatically with prune and self-heal; prod waits for a person to press Sync. |
| **Monitoring** (`monitoring/`) | kube-prometheus-stack values sized for kind, a ServiceMonitor for the API, a PodMonitor for a postgres-exporter sidecar, six alerts with runbooks and promtool unit tests, and a Grafana dashboard (request rate, errors, latency, restarts, DB connections). |
| **App patch** (`app-patches/`) | A two-file patch that adds `/metrics` to the FastAPI app. The chart works with or without it. |
| **Policy checks** (`k8spolicy/`) | A small Python package that checks rendered manifests for missing resources, missing probes, root containers, `latest` tags, missing NetworkPolicies, and hard-coded secrets. CI runs it on every render. |
| **Local workflow** (`Makefile`, `scripts/`) | `make up` creates a kind cluster, builds both images from your fleet-dvir clone, loads them into kind, installs the chart, and runs a smoke test. |
| **CI** (`.github/workflows/ci.yml`) | Lint, unit tests, `helm lint`, kubeconform, promtool, and an end-to-end job that deploys the real app into kind twice (with and without the metrics patch). |

## Architecture

### GitOps flow

```mermaid
flowchart LR
    dev[Developer] -->|pull request| repo[(This repo<br/>chart + values + gitops/)]
    ci[GitHub Actions<br/>lint, kubeconform, policy,<br/>promtool, kind e2e] -->|checks| repo
    repo -->|merge to main| argo

    subgraph cluster[Kubernetes cluster]
        argo[Argo CD<br/>root app of apps]
        argo -->|auto sync + self-heal| devns[fleet-dvir-dev]
        argo -.->|manual sync by<br/>prod-deployer role| prodns[fleet-dvir-prod]
        argo -->|auto sync| mon[monitoring<br/>kube-prometheus-stack<br/>+ alerts + dashboard]
    end

    img[(Container registry<br/>fleet-dvir images)] --> devns
    img --> prodns
```

### Inside one environment

```mermaid
flowchart LR
    user[Browser] --> ing[Ingress<br/>or port-forward]
    ing --> web

    subgraph ns[namespace fleet-dvir-dev · default-deny NetworkPolicy]
        web[web Deployment<br/>nginx :8080<br/>SPA + /api proxy]
        api[api Deployment<br/>uvicorn :8000<br/>HPA 1-3 pods]
        job[migrate Job<br/>Helm hook<br/>alembic upgrade head]
        db[(PostgreSQL StatefulSet<br/>PVC + exporter sidecar)]
        web -->|:8000| api
        api -->|:5432| db
        job -->|:5432| db
    end

    subgraph monitoring[namespace monitoring]
        prom[Prometheus] --> am[Alertmanager]
        prom --> graf[Grafana]
    end

    prom -.->|/metrics :8000<br/>only with the patch| api
    prom -.->|:9187| db
    prom -.-> ksm[kube-state-metrics<br/>+ kubelet]
```

The browser only talks to the web pods. nginx serves the React build and forwards `/api/*` to the API Service, so there is a single origin (no CORS to configure) and the API is never exposed directly. `/api/metrics` is blocked at nginx; Prometheus scrapes the API pods inside the cluster.

## How a deploy works

What happens when you merge a pull request that bumps the image tag in `values-dev.yaml`:

1. **CI checks the change.** `helm lint`, `helm template` for dev and prod, kubeconform against the Kubernetes 1.30 schemas, the policy checks, and the kind end-to-end job all have to pass before the merge.
2. **Argo CD notices the new commit** on `main` (it polls every 3 minutes by default, or immediately with a webhook) and renders the chart with `values-dev.yaml`.
3. **Sync waves order the rollout.** Wave 0: the Secret reference, ConfigMaps, Services, and the PostgreSQL StatefulSet. Argo CD waits until they are healthy.
4. **Wave 1: the migration Job.** It waits for PostgreSQL to accept connections, runs `alembic upgrade head` once, and exits. If it fails, the sync stops here and the old API pods keep serving the old schema.
5. **Wave 2: the API and web Deployments.** Rolling update with `maxSurge: 1, maxUnavailable: 0`: a new pod has to pass its readiness probe (`/health`, which runs `SELECT 1`) before an old pod is removed. Old pods get a 5-second `preStop` sleep so the Service stops sending them traffic before uvicorn shuts down.
6. **Self-heal keeps it that way.** If someone runs `kubectl scale` or `kubectl edit` in dev, Argo CD puts the declared state back.
7. **Prod is the same chart with `values-prod.yaml`**, but Argo CD only shows the diff. Someone with the `prod-deployer` role in the `fleet-dvir` AppProject reviews it and syncs. In prod the database is external, so the migration Job is a plain `pre-install,pre-upgrade` hook (Argo CD runs it as `PreSync`).

Without Argo CD (`make deploy` or `helm upgrade --install`), Helm does the same thing with its own hooks: the migration runs as `post-install` the first time (the in-cluster database doesn't exist before that) and `pre-upgrade` on every later upgrade.

## Run it locally

You need Docker Desktop, [kind](https://kind.sigs.k8s.io/) v0.24 or newer (from that release its default network plugin, kindnetd, implements NetworkPolicies; `make netpol-check` tells you if yours does), kubectl, Helm 3.14+, `make`, `openssl`, and a clone of fleet-dvir next to this repo:

```
parent-folder/
├── fleet-dvir/                  git clone https://github.com/Skull4721/fleet-dvir
└── k8s-gitops-observability/    this repo
```

Monitoring and Argo CD together need a few GB of memory. Give Docker Desktop at least 6 GB if you plan to run everything at once (Settings → Resources).

### Windows

Use WSL2 (Ubuntu) with Docker Desktop's WSL integration turned on (Settings → Resources → WSL integration). Inside the Ubuntu shell:

```bash
sudo apt-get update && sudo apt-get install -y make openssl
# kind, kubectl and helm: follow each project's Linux install instructions inside WSL
cd ~/code/k8s-gitops-observability
make up
```

Git Bash with `make` installed (for example `choco install make`) also works, but WSL2 is more reliable for the shell scripts. Clone both repos inside the WSL filesystem (`~/code/...`), not under `/mnt/c`, so Docker builds are fast.

### Mac / Linux

```bash
brew install kind kubectl helm   # or your package manager
cd k8s-gitops-observability
make up
```

### What `make up` does

```bash
make cluster   # kind cluster "fleet-dvir" (kind/cluster.yaml, ports 80/443 mapped)
make images    # docker build api + web from ../fleet-dvir (override with DVIR_SRC=...)
make load      # kind load docker-image (no registry needed)
make deploy    # random Secret (make secrets) + helm upgrade --install -f values-dev.yaml --wait
make smoke     # /healthz, /api/health through nginx, /api/metrics must be 404
```

Then try the app:

```bash
make seed      # demo users and trucks; prints the logins
make web       # http://localhost:8080  (Ctrl+C to stop)
```

The seed command prints the demo accounts and their password. They are for local clusters only. Other useful targets: `make status`, `make netpol-check`, `make down` (deletes the cluster). `make help` lists everything.

### Monitoring

```bash
make monitoring        # kube-prometheus-stack + ServiceMonitor/PodMonitor + alerts + dashboard
make grafana-password  # random admin password (generated into a Secret, never in git)
make grafana           # http://localhost:3000, user admin, dashboard "Fleet DVIR / Overview"
make prometheus        # http://localhost:9090/alerts
```

Without the metrics patch you'll see pod restarts, replica counts, CPU, the database panels, and the volume usage; the request panels say "no data".

### Turning on API metrics

The FastAPI app doesn't expose `/metrics` yet. [`app-patches/0001-add-prometheus-metrics.patch`](app-patches/0001-add-prometheus-metrics.patch) adds it (12 added lines in two files):

- `backend/requirements.txt`: `prometheus-fastapi-instrumentator>=8.1,<9`. Version 7.x crashes on current FastAPI releases (it doesn't understand FastAPI's newer included-router objects); I hit this while testing the patch, so the pin starts at 8.1.
- `backend/app/main.py`: instrument the app and expose `GET /metrics`, leaving `/health` and `/metrics` out of the numbers so probes and scrapes don't skew them.

It produces `http_requests_total{handler,method,status}` (status grouped as `2xx`/`4xx`/`5xx`), `http_request_duration_seconds` per route, and `http_request_duration_highr_seconds` (fine-grained buckets used for p95). You can apply it to your fleet-dvir clone permanently:

```bash
cd ../fleet-dvir && git apply ../k8s-gitops-observability/app-patches/0001-add-prometheus-metrics.patch
```

or let the build apply it to a temporary copy, leaving your clone untouched:

```bash
make images load deploy smoke PATCH_METRICS=1
```

`PATCH_METRICS=1` also sets the chart value `metrics.api.enabled=true`, which adds the `fleet-dvir.io/metrics: enabled` label to the API Service (the ServiceMonitor selects on it) and lets the `monitoring` namespace reach port 8000. With the value off, nothing tries to scrape the API, so there are no false "target down" alerts.

### Ingress (optional)

```bash
make ingress-nginx
make images load deploy WEB_URL=http://fleet-dvir.localtest.me HELM_EXTRA='--set ingress.enabled=true'
```

`*.localtest.me` resolves to 127.0.0.1, so no hosts-file edits are needed. The web image has the public URL baked in at build time (`VITE_API_URL`), which is why the image is rebuilt.

## GitOps with Argo CD on kind

Argo CD pulls from GitHub, so it deploys whatever is on `main` of the repo in the Application manifests. If you fork this repo, replace `https://github.com/Skull4721/k8s-gitops-observability.git` in `gitops/` with your fork's URL first.

```bash
make cluster images load     # cluster and local images (Argo CD can't build images)
make argocd-bootstrap        # installs Argo CD v2.13, creates the dev and Grafana Secrets,
                             # applies gitops/bootstrap/ (platform project + root app)
make argocd-password         # initial admin password
make argocd-ui               # https://localhost:8443 (self-signed certificate)
```

The root app then creates everything else from `gitops/apps/`:

| Application | Source | Sync |
| --- | --- | --- |
| `root` | `gitops/apps/` | automated, prune, self-heal |
| `monitoring` (wave -5) | kube-prometheus-stack 65.1.1 + `monitoring/kube-prometheus-stack-values.yaml` | automated, server-side apply for the large CRDs |
| `monitoring-config` (wave -4) | `monitoring/` (kustomize: monitors, rules, dashboard ConfigMap) | automated |
| `fleet-dvir-dev` | `charts/fleet-dvir` + `values-dev.yaml` | automated, prune, self-heal |
| `fleet-dvir-prod` | `charts/fleet-dvir` + `values-prod.yaml` | **manual** |

On kind, `fleet-dvir-prod` stays OutOfSync on purpose: it points at registry images and a managed database that don't exist locally. It is there to show the approval gate and the prod configuration in the UI.

Try self-heal: `kubectl -n fleet-dvir-dev scale deploy/fleet-dvir-web --replicas=0` and watch Argo CD scale it back.

## Secrets

No secret value is stored in this repo, and a test fails if one is added to a values file.

- **Local:** `make secrets` runs `scripts/create-dev-secrets.sh`, which generates a random database password and JWT secret, writes them to a private temp file, and creates `fleet-dvir-secrets` from it (so they never show up in `ps`). It never overwrites an existing Secret, because the database volume was initialized with that password.
- **Quick `helm install` with default values:** the chart generates the Secret itself and reuses it on upgrade via `lookup`. This doesn't work with Argo CD (it renders with `helm template`, where `lookup` returns nothing), so the GitOps values use `secrets.existingSecret`.
- **Production:** the chart only needs a Secret named in `secrets.existingSecret` with `DATABASE_URL` and `JWT_SECRET`. Create it with one of these and commit only the reference:

  [External Secrets Operator](https://external-secrets.io/) pulls from a cloud secret manager:

  ```yaml
  apiVersion: external-secrets.io/v1beta1
  kind: ExternalSecret
  metadata:
    name: fleet-dvir-secrets
    namespace: fleet-dvir-prod
  spec:
    refreshInterval: 1h
    secretStoreRef:
      kind: ClusterSecretStore
      name: aws-secrets-manager        # or gcp-secret-manager, azure-key-vault, vault
    target:
      name: fleet-dvir-secrets
      creationPolicy: Owner
    data:
      - secretKey: DATABASE_URL
        remoteRef: { key: prod/fleet-dvir, property: database_url }
      - secretKey: JWT_SECRET
        remoteRef: { key: prod/fleet-dvir, property: jwt_secret }
  ```

  [Sealed Secrets](https://github.com/bitnami-labs/sealed-secrets) encrypts the Secret so the encrypted form can live in git:

  ```bash
  kubectl create secret generic fleet-dvir-secrets -n fleet-dvir-prod \
    --from-env-file=prod.env --dry-run=client -o yaml \
    | kubeseal --controller-namespace kube-system -o yaml > gitops/secrets/fleet-dvir-prod.sealed.yaml
  ```

  Either way, the API pods read the Secret at startup; after rotating it, run `kubectl rollout restart deploy/fleet-dvir-api` (or add [Reloader](https://github.com/stakater/Reloader)).

## Alerts and runbooks

Alerts live in [`monitoring/prometheus-rules.yaml`](monitoring/prometheus-rules.yaml). Each has a `runbook_url` pointing at its section below, and a promtool unit test in [`monitoring/tests/alerts_test.yaml`](monitoring/tests/alerts_test.yaml) that checks both when it fires and when it must stay quiet. A pytest check fails if an alert has no runbook heading here.

| Alert | Severity | Fires when | Needs metrics patch |
| --- | --- | --- | --- |
| FleetDvirApiDown | critical | no API pod available, or no API target scrapeable, for 2m | no |
| FleetDvirApiHigh5xxRate | critical | more than 5% of requests are 5xx for 5m (with at least 0.1 req/s) | yes |
| FleetDvirApiHighLatencyP95 | warning | p95 latency above 1s for 10m | yes |
| FleetDvirPodCrashLooping | warning | a container is in CrashLoopBackOff for 5m | no |
| FleetDvirDatabaseDown | critical | the exporter can't reach PostgreSQL, or the DB pod isn't ready, for 2m | no |
| FleetDvirPvcAlmostFull | warning | a volume has less than 15% free for 10m | no |

In every runbook, `$NS` is the namespace from the alert (`fleet-dvir-dev` or `fleet-dvir-prod`).

#### FleetDvirApiDown

**Impact:** drivers can't submit inspections; mechanics can't close work orders.

1. `kubectl -n $NS get deploy,pods -l app.kubernetes.io/component=api`. Are pods Pending, CrashLoopBackOff, or Running but not Ready?
2. **Running but not Ready:** the readiness probe runs `SELECT 1`, so the database is usually the cause. Check FleetDvirDatabaseDown and `kubectl -n $NS logs deploy/fleet-dvir-api`.
3. **CrashLoopBackOff:** see FleetDvirPodCrashLooping. A missing or short `JWT_SECRET` stops the app at import time.
4. **Pending:** `kubectl -n $NS describe pod <pod>`. Look for insufficient CPU/memory or an image that can't be pulled.
5. **Pods are fine but the alert came from `up == 0`:** Prometheus can't scrape. Check that the NetworkPolicy allows the `monitoring` namespace (`metrics.api.enabled=true`) and that the image includes the metrics patch.
6. If a deploy just happened, roll back: revert the commit (dev) or sync the previous revision in Argo CD; with plain Helm, `helm rollback fleet-dvir -n $NS`.

#### FleetDvirApiHigh5xxRate

**Impact:** a share of user actions fail with "Request failed (500)".

1. Find the failing routes: in Grafana, "Responses by status class" and "Request rate by route", or in Prometheus `sum by (handler) (rate(http_requests_total{job="fleet-dvir-api", status="5xx"}[5m]))`.
2. Read the tracebacks: `kubectl -n $NS logs deploy/fleet-dvir-api --since=15m | grep -B2 -A20 Traceback`.
3. Database errors (`OperationalError`, `too many connections`): check the DB connections panel against `max_connections`; see FleetDvirDatabaseDown.
4. `UndefinedTable` / `UndefinedColumn` after a deploy: the migration didn't run or failed. `kubectl -n $NS get jobs` and `kubectl -n $NS logs job/fleet-dvir-migrate`. Roll back the app version until the migration is fixed.
5. If errors started with a deploy, roll back first, investigate second.

#### FleetDvirApiHighLatencyP95

**Impact:** the app feels slow; at worst, requests time out at nginx (30s).

1. Check CPU in Grafana ("CPU by pod") and the HPA: `kubectl -n $NS get hpa`. If pods are at their CPU limit and the HPA is at `maxReplicas`, raise `api.autoscaling.maxReplicas` or the CPU limit.
2. Logins are slow on purpose (PBKDF2 password hashing, `PASSWORD_ITERATIONS`). A login storm raises p95 without anything being wrong; compare "Request rate by route".
3. Slow queries: `kubectl -n $NS exec -it fleet-dvir-postgresql-0 -c postgresql -- psql -U dvir -d dvir -c "select now()-query_start as age, state, left(query,80) from pg_stat_activity where state <> 'idle' order by age desc;"`.
4. Check the node: `kubectl top nodes` (needs metrics-server) or the kube-prometheus-stack "Node Exporter" dashboards.

#### FleetDvirPodCrashLooping

**Impact:** depends on the pod; one crash-looping replica is usually absorbed by the others.

1. `kubectl -n $NS logs <pod> -c <container> --previous` shows why the last run ended.
2. `kubectl -n $NS describe pod <pod>`: `OOMKilled` means the memory limit is too low for the workload; raise it in the values file.
3. Read-only filesystem errors (`EROFS`, "Read-only file system"): the process writes somewhere other than `/tmp`. Add an `emptyDir` for that path rather than turning off `readOnlyRootFilesystem`.
4. Configuration: `JWT_SECRET must be set...` means the Secret is missing a key or the value is shorter than 32 characters.
5. If it started with a deploy, roll back.

#### FleetDvirDatabaseDown

**Impact:** the whole app is down: API pods fail readiness and are removed from the Service.

1. `kubectl -n $NS get pod fleet-dvir-postgresql-0` and `kubectl -n $NS logs fleet-dvir-postgresql-0 -c postgresql`.
2. `No space left on device`: see FleetDvirPvcAlmostFull.
3. `password authentication failed` in the exporter or API logs: the Secret changed after the volume was initialized. PostgreSQL keeps the password it was created with; restore the old Secret value or change the password with `ALTER USER`.
4. Pod Pending: the PVC can't attach (`kubectl -n $NS describe pvc data-fleet-dvir-postgresql-0`).
5. External database (prod): check the provider's console and that the API NetworkPolicy's `externalDatabase.cidr` still matches the database subnet.

#### FleetDvirPvcAlmostFull

**Impact:** at 100% PostgreSQL stops accepting writes and may refuse to start.

1. `kubectl -n $NS exec fleet-dvir-postgresql-0 -c postgresql -- df -h /var/lib/postgresql/data`.
2. See what is large: `psql -U dvir -d dvir -c "select relname, pg_size_pretty(pg_total_relation_size(relid)) from pg_catalog.pg_statio_user_tables order by pg_total_relation_size(relid) desc limit 10;"`.
3. Grow the volume if the StorageClass allows it (`allowVolumeExpansion: true`): `kubectl -n $NS patch pvc data-fleet-dvir-postgresql-0 -p '{"spec":{"resources":{"requests":{"storage":"5Gi"}}}}'`, then raise `postgresql.persistence.size` in the values file so git matches. kind's `local-path` StorageClass can't expand; recreate the cluster with a bigger default.
4. Long term: an audit-log retention policy, or a managed database with storage autoscaling.

## Testing

| What | Where | Runs locally without a cluster |
| --- | --- | --- |
| Policy engine unit tests (resources, probes, security context, image tags, NetworkPolicy coverage, secret detection) | `tests/unit/` | yes |
| Argo CD manifests: valid apps/projects, dev automated + self-heal, prod manual, paths and value files exist, waves ordered | `tests/repo/test_gitops_files.py` | yes |
| Alert rules: conventions, all six alerts present, runbook anchors exist in this README, every alert unit-tested, dashboard valid and regenerated | `tests/repo/test_monitoring_files.py` | yes |
| Values files validated against `values.schema.json`, no secrets in values, shell script syntax, patch content | `tests/repo/test_chart_files.py` | yes |
| promtool `check rules` (alerts + every dashboard query) and `test rules` | `tests/repo/test_monitoring_files.py`, `make rules-test` | needs promtool |
| Rendered chart: all policies pass for dev/prod, hook annotations per mode, HPA owns replicas, metrics toggle, NetworkPolicy peers, guard rails (`latest` tag, external DB without a Secret, TLS without a cert) | `tests/rendered/` | needs helm |
| End to end: build fleet-dvir images, kind, `helm install`, smoke test, seed + login through nginx, `helm upgrade` (pre-upgrade hook), NetworkPolicy probe | CI `e2e` job (twice: with and without the metrics patch) | needs Docker + kind |

```bash
python -m venv .venv && source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
ruff check .
pytest --cov                    # helm/promtool tests skip with a reason if the tools are missing
make lint render rules-test     # with helm and promtool installed
```

CI fails if any test is skipped, so the helm and promtool tests always run there.

## Design decisions and trade-offs

**PostgreSQL in a StatefulSet vs. a managed database.** The chart can run PostgreSQL itself so the whole stack works on a laptop and in CI with no cloud account. That copy is a single pod on a single volume: no replication, no automated backups, no point-in-time recovery, and upgrades of the major version are manual. `values-prod.yaml` therefore sets `postgresql.enabled: false` and points at a managed database (RDS, Cloud SQL, Azure Flexible Server), where backups, failover, and patching are the provider's job. If the database has to stay in the cluster, the next step is an operator such as CloudNativePG, not a bigger StatefulSet.

**Migration hook timing.** The task was a `pre-install,pre-upgrade` hook so API pods never race on migrations, and that is what prod gets. With the in-cluster database, a `pre-install` hook can't work on the first install: Helm runs it before creating anything, so there is no database to migrate. The chart picks the hook automatically: `post-install,pre-upgrade` with the in-cluster DB (plus an Argo CD `Sync` hook in wave 1, between the DB and the API), `pre-install,pre-upgrade` with an external one. The cost: on the very first install with the in-cluster DB, the API pods can be Ready for a few seconds before the tables exist. Upgrades always migrate before new pods start. Either way, the API container no longer runs `alembic` at startup (the image's default command does), so three replicas never run migrations at once.

**Liveness is a TCP check; readiness calls `/health`.** `/health` runs `SELECT 1`. Using it for liveness would make Kubernetes restart every API pod whenever the database blips, turning a database problem into a crash loop. Readiness takes pods out of the Service instead, and they come back on their own.

**nginx proxies `/api`.** The React build has its API URL baked in at build time. Pointing it at `<web origin>/api` means one hostname, one TLS certificate, no CORS, and the API never needs its own Ingress. The nginx config is replaced by a ConfigMap so the stock `nginx:alpine` image can run as UID 101 on port 8080 with a read-only root filesystem, without changing fleet-dvir's Dockerfile.

**Memory limits always, CPU limits as a choice.** The policy check requires CPU and memory requests and a memory limit. CPU limits are set in the values but not required by the policy: they cause throttling even when the node is idle, and some teams prefer requests only. A memory limit is what protects the node.

**Default deny per release, not per namespace.** The default-deny NetworkPolicy selects the release's pods, so installing the chart into a shared namespace doesn't cut off someone else's workloads. In a namespace you own, a namespace-wide default deny (managed by the platform team) is stricter.

**Monitors live in `monitoring/`, not in the chart.** The ServiceMonitor and PodMonitor select pods by label across the fleet-dvir namespaces and set a fixed `job` label, so alerts and dashboards don't depend on the Helm release name, and the chart installs on clusters that don't have the Prometheus Operator CRDs.

**HPA on CPU only.** The API is CPU-bound on logins (password hashing). Scaling on request rate or latency would need prometheus-adapter or KEDA, which is more moving parts than this app needs today.

**Images are loaded into kind, not pushed.** `pullPolicy: Never` in dev makes a missing image fail loudly instead of silently pulling something else. Prod values use a registry and an explicit tag (or a digest).

## Limitations

- **Not run end to end on my build machine.** Docker Hub and the Helm download site are blocked in the environment where this repo was written, so real `helm`, kind, and the image builds were not run there. The CI workflow runs all of them (`helm lint`, kubeconform, the rendered-chart tests, and the kind e2e job); check the Actions tab for the current result. What did run locally: ruff, the full pytest suite, promtool `check rules` and `test rules`, kubeconform on the Argo CD and monitoring manifests, and the metrics patch applied to fleet-dvir and exercised against a local PostgreSQL (`/metrics` returned the expected series). The chart templates were rendered with a throwaway approximation of Helm's template engine (Go's `text/template` plus the handful of Helm functions the chart uses); those renders passed the rendered-chart tests, the policy checks, and kubeconform, but that is not a substitute for real Helm.
- The in-cluster PostgreSQL has no backups. For anything beyond a demo, use a managed database or add scheduled `pg_dump` / Velero snapshots.
- Prod values reference `ghcr.io/skull4721/fleet-dvir-*` images and a managed database that don't exist yet; they show the intended production shape.
- No alert routing: Alertmanager sends everything to a null receiver locally.
- Alerts match deployments by name (`.+-api`, `.+-postgresql`) within `fleet-dvir-*` namespaces. A different naming scheme needs the regexes updated.
- Prometheus keeps 3 days of data on an `emptyDir`; a restart loses history.
- The Ingress is plain HTTP on kind; TLS is configured in prod values via cert-manager, which this repo doesn't install.

## Ideas for later

- A release workflow in fleet-dvir that pushes images to GHCR and opens a PR here to bump the dev tag (Argo CD Image Updater or Renovate).
- SLO-based burn-rate alerts (e.g., with Sloth or Pyrra) instead of fixed thresholds.
- CloudNativePG for an in-cluster database with replicas and backups to object storage.
- Kyverno or Gatekeeper to enforce the same policies at admission time, not only in CI.
- OpenTelemetry tracing from FastAPI to Tempo, linked from the Grafana latency panels.

## Repository layout

```
charts/fleet-dvir/        Helm chart (values.yaml, values-dev.yaml, values-prod.yaml, values.schema.json)
gitops/bootstrap/         applied once by hand: platform AppProject + root app
gitops/apps/              everything Argo CD manages (projects, monitoring, dev, prod)
monitoring/               kube-prometheus-stack values, monitors, PrometheusRule, dashboard, promtool tests
app-patches/              optional patch that adds /metrics to fleet-dvir
k8spolicy/                Python policy checks used by tests and CI
scripts/                  image build, secrets, smoke test, NetworkPolicy probe, dashboard generator
kind/cluster.yaml         local cluster definition
tests/                    unit, repo-level, and rendered-chart tests
```

## License

MIT. See [LICENSE](LICENSE).
