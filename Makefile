SHELL := /usr/bin/env bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help
.NOTPARALLEL:

DVIR_SRC      ?= ../fleet-dvir
CLUSTER       ?= fleet-dvir
NAMESPACE     ?= fleet-dvir-dev
RELEASE       ?= fleet-dvir
TAG           ?= dev
WEB_URL       ?= http://localhost:8080
PATCH_METRICS ?= 0
SECRET_NAME   ?= fleet-dvir-secrets
CHART         := charts/fleet-dvir
KPS_VERSION   ?= 96.9.2
ARGOCD_VERSION ?= v3.6.7
PYTHON        ?= python3
export KUBE_CONTEXT := kind-$(CLUSTER)
KUBECTL       := kubectl --context kind-$(CLUSTER)
HELM          := helm --kube-context kind-$(CLUSTER)

HELM_EXTRA :=
ifeq ($(PATCH_METRICS),1)
HELM_EXTRA += --set metrics.api.enabled=true
endif

.PHONY: help
help: ## list targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- cluster + app
.PHONY: tools
tools: ## check that docker, kind, kubectl and helm are installed
	@for t in docker kind kubectl helm openssl; do command -v $$t >/dev/null || { echo "missing: $$t"; exit 1; }; done
	@echo "all tools found"

.PHONY: cluster
cluster: tools ## create the kind cluster (idempotent)
	@kind get clusters 2>/dev/null | grep -qx '$(CLUSTER)' || kind create cluster --name $(CLUSTER) --config kind/cluster.yaml
	$(KUBECTL) wait --for=condition=Ready node --all --timeout=120s

.PHONY: images
images: ## build api + web images from DVIR_SRC (PATCH_METRICS=1 adds /metrics)
	scripts/build-images.sh "$(DVIR_SRC)" "$(TAG)" "$(WEB_URL)" "$(PATCH_METRICS)"

.PHONY: load
load: ## copy the images into the kind node (no registry needed)
	kind load docker-image --name $(CLUSTER) fleet-dvir-api:$(TAG) fleet-dvir-web:$(TAG)

.PHONY: secrets
secrets: ## create the app Secret with random values (idempotent)
	scripts/create-dev-secrets.sh $(NAMESPACE) $(SECRET_NAME) $(RELEASE)

.PHONY: deploy
deploy: secrets ## helm upgrade --install with values-dev.yaml
	$(HELM) upgrade --install $(RELEASE) $(CHART) -n $(NAMESPACE) --create-namespace \
	  -f $(CHART)/values-dev.yaml --set api.image.tag=$(TAG) --set web.image.tag=$(TAG) $(HELM_EXTRA) \
	  --wait --timeout 6m
	$(KUBECTL) -n $(NAMESPACE) rollout status deploy/$(RELEASE)-api --timeout=120s
	$(KUBECTL) -n $(NAMESPACE) rollout status deploy/$(RELEASE)-web --timeout=120s

.PHONY: smoke
smoke: ## /healthz, /api/health end to end through port-forward
	scripts/smoke-test.sh $(NAMESPACE) $(RELEASE) $(PATCH_METRICS)

.PHONY: netpol-check
netpol-check: ## prove web->api is allowed and other pods are blocked
	scripts/check-network-policy.sh $(NAMESPACE) $(RELEASE)

.PHONY: up
up: cluster images load deploy smoke ## everything: cluster, images, deploy, smoke test

.PHONY: web
web: ## open the app on http://localhost:8080 (Ctrl+C to stop)
	$(KUBECTL) -n $(NAMESPACE) port-forward svc/$(RELEASE)-web 8080:80

.PHONY: status
status: ## pods, jobs, hpa, pvc in the app namespace
	$(KUBECTL) -n $(NAMESPACE) get deploy,sts,pods,jobs,hpa,pdb,pvc,networkpolicy

.PHONY: down
down: ## delete the kind cluster
	kind delete cluster --name $(CLUSTER)

# ---------------------------------------------------------------- monitoring
.PHONY: monitoring
monitoring: ## install kube-prometheus-stack + fleet-dvir alerts/dashboards
	scripts/create-grafana-secret.sh monitoring
	$(HELM) repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update >/dev/null
	$(HELM) upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
	  --version $(KPS_VERSION) -n monitoring --create-namespace \
	  -f monitoring/kube-prometheus-stack-values.yaml --wait --timeout 10m
	$(KUBECTL) apply -k monitoring/

.PHONY: grafana
grafana: ## Grafana on http://localhost:3000
	$(KUBECTL) -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80

.PHONY: prometheus
prometheus: ## Prometheus on http://localhost:9090
	$(KUBECTL) -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090

# ---------------------------------------------------------------- GitOps
.PHONY: argocd
argocd: ## install Argo CD into the cluster
	$(KUBECTL) create namespace argocd --dry-run=client -o yaml | $(KUBECTL) apply -f -
	$(KUBECTL) apply -n argocd --server-side \
	  -f https://raw.githubusercontent.com/argoproj/argo-cd/$(ARGOCD_VERSION)/manifests/install.yaml
	$(KUBECTL) -n argocd rollout status deploy/argocd-server --timeout=300s

.PHONY: argocd-bootstrap
argocd-bootstrap: argocd secrets ## hand the cluster to Argo CD (app of apps)
	scripts/create-grafana-secret.sh monitoring
	$(KUBECTL) apply -f gitops/bootstrap/platform-project.yaml
	$(KUBECTL) apply -f gitops/bootstrap/root.yaml

.PHONY: argocd-ui
argocd-ui: ## Argo CD UI on https://localhost:8443
	$(KUBECTL) -n argocd port-forward svc/argocd-server 8443:443

# ---------------------------------------------------------------- checks (no cluster needed)
BUILD := build

.PHONY: lint
lint: ## ruff + helm lint (dev and prod values)
	$(PYTHON) -m ruff check .
	helm lint $(CHART) -f $(CHART)/values-dev.yaml
	helm lint $(CHART) -f $(CHART)/values-prod.yaml

.PHONY: render
render: ## helm template dev + prod into build/
	@mkdir -p $(BUILD)
	helm template $(RELEASE) $(CHART) -n fleet-dvir-dev -f $(CHART)/values-dev.yaml > $(BUILD)/dev.yaml
	helm template $(RELEASE) $(CHART) -n fleet-dvir-prod -f $(CHART)/values-prod.yaml > $(BUILD)/prod.yaml
	$(PYTHON) -m k8spolicy check $(BUILD)/dev.yaml
	$(PYTHON) -m k8spolicy check $(BUILD)/prod.yaml

.PHONY: rules-test
rules-test: ## promtool check + unit-test the alert rules and dashboard queries
	$(PYTHON) -m k8spolicy extract-rules monitoring/prometheus-rules.yaml $(BUILD)/prometheus-rules.yaml
	$(PYTHON) -m k8spolicy dashboard-rules monitoring/dashboards/fleet-dvir.json $(BUILD)/dashboard-queries.yaml
	promtool check rules $(BUILD)/prometheus-rules.yaml $(BUILD)/dashboard-queries.yaml
	promtool test rules monitoring/tests/alerts_test.yaml

.PHONY: test
test: ## pytest (rendered-chart tests skip when helm is missing)
	$(PYTHON) -m pytest

.PHONY: clean
clean: ## remove build output and caches
	rm -rf $(BUILD) .pytest_cache .ruff_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
