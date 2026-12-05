# NYC 311 Lakehouse: targets for the local k3d cluster (infra/k3d/README.md, ADR 0002).
# Written for GNU Make 3.81, the macOS default: no .ONESHELL, so every recipe line runs in its own
# shell and multi-line shell logic uses backslash continuations.

CLUSTER_NAME    := nyc311-lakehouse
CLUSTER_CONFIG  := infra/k3d/cluster.yaml
CLUSTER_CONTEXT := k3d-$(CLUSTER_NAME)
KUBECONFIG_DIR  := $(HOME)/.kube
KUBECONFIG_FILE := $(KUBECONFIG_DIR)/nyc311-lakehouse
DATA_VOLUME     := nyc311-lakehouse-storage
K3D_VERSION     := v5.9.0

# k3d helper images (load balancer and tools), pinned by their multi-arch index digests
# (linux/arm64 and linux/amd64), read with `docker buildx imagetools inspect` on 2026-12-05.
# k3d v5.9.0 reads these two variables (pkg/types/images.go); without them it pulls the tags only.
K3D_IMAGE_LOADBALANCER := ghcr.io/k3d-io/k3d-proxy:5.9.0@sha256:7be40abfeb6ac9a81d0d4157a7cbf3aacc68a64a1780ca2efb160f1aea915177
K3D_IMAGE_TOOLS        := ghcr.io/k3d-io/k3d-tools:5.9.0@sha256:c57abce697e66feeb826922718738fe186b47779312d49d4e51e6fb9b8a6f34d

K3D     := K3D_IMAGE_LOADBALANCER=$(K3D_IMAGE_LOADBALANCER) K3D_IMAGE_TOOLS=$(K3D_IMAGE_TOOLS) k3d
KUBECTL := kubectl --kubeconfig $(KUBECONFIG_FILE) --context $(CLUSTER_CONTEXT)

.DEFAULT_GOAL := help
.PHONY: help check-k3d cluster cluster-delete data-delete

help: ## Show the available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  %-16s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# `docker info` is not enough: Docker Desktop can answer it while refusing every other API call
# (for example when an organization sign-in is enforced), so this makes a real API call.
check-k3d: ## Check that the Docker API is usable and that k3d has the pinned version
	@err="$$(docker volume ls -q 2>&1 >/dev/null)" || { \
	  echo "Docker is not usable: docker volume ls failed with:" >&2; echo "$$err" >&2; exit 1; \
	}
	@command -v k3d >/dev/null 2>&1 || { echo "k3d is not installed." >&2; exit 1; }
	@actual="$$(k3d version | sed -n 's/^k3d version //p')"; \
	if [ "$$actual" != "$(K3D_VERSION)" ]; then \
	  echo "k3d $(K3D_VERSION) is required, found $${actual:-none}." >&2; exit 1; \
	fi

# Idempotent: an existing cluster is started (nodes that already run are skipped), never
# recreated, so changes to the config need cluster-delete first. The data volume is created
# before the cluster and carries no k3d label, so that `k3d cluster delete` keeps it. If the
# volume can be neither found nor created, the target stops before k3d runs.
cluster: check-k3d ## Create the cluster or start it, then write ~/.kube/nyc311-lakehouse
	@if k3d cluster list $(CLUSTER_NAME) >/dev/null 2>&1; then \
	  echo "Cluster $(CLUSTER_NAME) exists: starting it if it is stopped. Config changes need make cluster-delete first."; \
	  $(K3D) cluster start $(CLUSTER_NAME); \
	else \
	  if ! docker volume inspect $(DATA_VOLUME) >/dev/null 2>&1; then \
	    docker volume create --label nyc311-lakehouse.purpose=persistent-volumes $(DATA_VOLUME) >/dev/null || { \
	      echo "Could not create the data volume $(DATA_VOLUME) (Docker error above); the cluster was not created." >&2; exit 1; \
	    }; \
	  fi; \
	  $(K3D) cluster create --config $(CLUSTER_CONFIG); \
	fi
	@mkdir -p $(KUBECONFIG_DIR)
	@chmod 700 $(KUBECONFIG_DIR)
	@umask 077 && k3d kubeconfig write $(CLUSTER_NAME) --output $(KUBECONFIG_FILE) --overwrite --kubeconfig-switch-context >/dev/null
	@chmod 600 $(KUBECONFIG_FILE)
	@echo "Kubeconfig: $(KUBECONFIG_FILE), context $(CLUSTER_CONTEXT)"
	$(KUBECTL) get nodes -o wide

# The kubeconfig holds the cluster's admin credentials, so it goes with the cluster.
cluster-delete: check-k3d ## Delete the cluster and its kubeconfig; keeps the data volume
	@if k3d cluster list $(CLUSTER_NAME) >/dev/null 2>&1; then \
	  k3d cluster delete $(CLUSTER_NAME); \
	else \
	  echo "Cluster $(CLUSTER_NAME) does not exist."; \
	fi
	@rm -f $(KUBECONFIG_FILE)
	@echo "Data volume $(DATA_VOLUME) kept; make data-delete CONFIRM=$(CLUSTER_NAME) deletes it."

# Deletes every persistent-volume file, for the rebuild-from-zero test (Phase 7). No other target
# calls it, and it runs only with CONFIRM given on the command line and the cluster deleted.
data-delete: check-k3d ## Delete the data volume; needs CONFIRM=nyc311-lakehouse and no cluster
	@if [ "$(origin CONFIRM)" != "command line" ] || [ "$(CONFIRM)" != "$(CLUSTER_NAME)" ]; then \
	  echo "Refusing: this deletes all files in $(DATA_VOLUME). Run: make data-delete CONFIRM=$(CLUSTER_NAME)" >&2; exit 1; \
	fi
	@if k3d cluster list $(CLUSTER_NAME) >/dev/null 2>&1; then \
	  echo "Refusing: cluster $(CLUSTER_NAME) still exists. Run make cluster-delete first." >&2; exit 1; \
	fi
	@if docker volume inspect $(DATA_VOLUME) >/dev/null 2>&1; then \
	  docker volume rm $(DATA_VOLUME); \
	else \
	  echo "Volume $(DATA_VOLUME) does not exist."; \
	fi
