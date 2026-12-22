# Fleet DVIR on Kubernetes

A driver submits a vehicle inspection through the web app. Nginx forwards the request to the FastAPI service, which writes the report to PostgreSQL. This repository packages that request path for Kubernetes and tracks where it can fail.

The [Helm chart](charts/fleet-dvir) runs the web and API containers without root privileges. A migration job updates the database schema. Each release starts with a network policy that denies traffic in both directions. Separate rules cover DNS, the ingress controller, application traffic and monitoring.

## Two deployment profiles

[Development](charts/fleet-dvir/values-dev.yaml) uses a single PostgreSQL instance with persistent storage. [Production](charts/fleet-dvir/values-prod.yaml) models an external database, TLS and an autoscaled API. Its registry tags, host, subnet and certificate issuer are examples. Both profiles reference a Secret supplied outside Git.

[Argo CD](gitops) syncs development automatically. Production changes wait for manual sync. The [policy checks](k8spolicy) examine rendered workloads before deployment, including their resource requests, probes, image references and network policies. Enforcement depends on the cluster network plugin.

## What the alerts mean

[Prometheus rules](monitoring/prometheus-rules.yaml) and the [Grafana dashboard](monitoring/dashboards/fleet-dvir.json) share the same request and infrastructure metrics. Request rate and latency depend on the [instrumented API build](app-patches/0001-add-prometheus-metrics.patch). The web proxy keeps the metrics endpoint internal.

### FleetDvirApiDown

No API replica is available or Prometheus has lost contact with all its targets for two minutes. Replica counts distinguish a failed rollout from a scrape problem.

### FleetDvirApiHigh5xxRate

Server errors exceed 5% of requests for five minutes. A simultaneous database alert helps explain failures across otherwise unrelated routes.

### FleetDvirApiHighLatencyP95

The 95th percentile of request duration stays above one second for ten minutes. The dashboard puts slow requests alongside traffic volume and error rates.

### FleetDvirPodCrashLooping

A container keeps exiting. Its last termination reason distinguishes a memory limit from a startup failure.

### FleetDvirDatabaseDown

The database exporter cannot reach PostgreSQL or the database pod has no ready replica. Either can coincide with the API falling out of readiness.

### FleetDvirPvcAlmostFull

Less than 15% of a persistent volume remains free for ten minutes. This alert covers cluster storage. A managed database has separate capacity metrics.
