# 0002. Local Kubernetes with k3d on Docker Desktop

- Status: Accepted
- Date: 2026-12-01

## Context

The platform runs on one Mac M1 (arm64) with 32 GB RAM. We want the same tooling as in production: Kubernetes, Helm and Terraform. The GCP free trial credit is limited ($300 for 3 months), so cloud is reserved for an optional later GKE deployment.

## Decision

Use k3d (k3s in Docker) on Docker Desktop, with the cluster defined in a config file.

- The Kubernetes API and all published ports bind to 127.0.0.1.
- The cluster uses a separate kubeconfig at `~/.kube/nyc311-lakehouse`; the default `~/.kube/config` is never touched.

## Consequences

**Positive**

- A cluster is created or deleted in about a minute.
- No cost.
- The same Helm and Terraform code can later target GKE.

**Negative**

- Everything runs on one laptop: no real high availability, and capacity is limited to its CPU and memory.
- Every image must support linux/arm64.
- k3s differs in small ways from managed Kubernetes.

## Alternatives considered

- kind: very similar; kept as the fallback.
- minikube: heavier, VM-based setup.
- GKE from day one: cost, and a slower feedback loop.
