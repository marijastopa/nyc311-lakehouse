# Local k3d cluster

The platform runs on one k3d cluster (k3s in Docker) on the developer's Mac, created from [cluster.yaml](cluster.yaml) by the root [Makefile](../../Makefile). Why k3d, and why it binds only to 127.0.0.1 with a separate kubeconfig: [ADR 0002](../../docs/adr/0002-local-kubernetes-with-k3d.md). The reason for each setting is in a comment next to it in `cluster.yaml`.

| File | Content |
|---|---|
| `cluster.yaml` | k3d config, schema `k3d.io/v1alpha5` |
| `k3d-v1alpha5.schema.json` | The upstream k3d schema, unchanged |
| `policy.schema.json` | Project rules on top of the upstream schema |

## Make targets

| Target | What it does |
|---|---|
| `make` or `make help` | Lists the targets. |
| `make check-k3d` | Checks that the Docker API answers a real call (`docker volume ls`), printing its error if not, and that k3d is exactly v5.9.0. |
| `make cluster` | Creates the cluster, or starts it if it exists (never recreates it); then writes `~/.kube/nyc311-lakehouse` (directory 700, file 600) and shows the nodes. A changed `cluster.yaml` takes effect only after `make cluster-delete`. |
| `make cluster-delete` | Deletes the cluster and its kubeconfig; keeps the data volume. Works when the cluster does not exist. |
| `make data-delete CONFIRM=nyc311-lakehouse` | Deletes the data volume. Refuses without `CONFIRM` on the command line or while the cluster exists. Meant for the rebuild-from-zero test; no other target calls it. |

Every `kubectl` call in the Makefile passes `--kubeconfig ~/.kube/nyc311-lakehouse --context k3d-nyc311-lakehouse`, so it never depends on the current context.

## Pinned versions

| Component | Version | Pinned by |
|---|---|---|
| k3d | v5.9.0 | `make check-k3d` refuses any other version |
| k3s | v1.36.7-k3s1 | tag and multi-arch index digest in `cluster.yaml` |
| k3d load balancer | `ghcr.io/k3d-io/k3d-proxy:5.9.0` | tag and index digest, `K3D_IMAGE_LOADBALANCER` in the Makefile |
| k3d tools | `ghcr.io/k3d-io/k3d-tools:5.9.0` | tag and index digest, `K3D_IMAGE_TOOLS` in the Makefile |

The three image indexes contain linux/arm64 and linux/amd64 (checked with `docker buildx imagetools inspect` on 2026-12-05). k3s v1.36.7 is the latest patch of v1.36, the minor that k3d v5.9.0 defaults to.

## Container runtime

The cluster runs in Docker. Docker Desktop on a managed laptop may require signing in to an organization account; until then it refuses API calls with "Sign in to continue using Docker Desktop", although `docker info` still answers. `make check-k3d` therefore makes a real API call and stops with Docker's error. The container runtime for this project is not decided yet; an update of ADR 0002 will follow.

## Security properties and their limits

- **Loopback only.** The Kubernetes API is published on 127.0.0.1:6550 and the reserved ingress port on 127.0.0.1:8080; nothing else is published. The policy schema rejects a published port, an API address or a created registry that is not on 127.0.0.1. This keeps the cluster unreachable from the network; any process or user on the Mac itself can still connect to these ports.
- **Separate kubeconfig.** k3d never writes `~/.kube/config` and never switches its context (`updateDefaultKubeconfig` and `switchCurrentContext` are false, enforced by the policy schema). The kubeconfig at `~/.kube/nyc311-lakehouse` holds cluster-admin credentials; it is readable only by the owner and deleted with the cluster.
- **No bundled ingress or service load balancer.** Traefik and servicelb are disabled; the ingress controller will be a pinned Helm release in Terraform.
- **Secrets encrypted at rest** (`--secrets-encryption`, provider aescbc, required by the policy schema). The key is stored on the same node, next to the datastore (`/var/lib/rancher/k3s/server/cred/`), so this protects only a copy of the datastore made without the key. It does not protect against anyone who can access the node container or the Docker VM.
- **No host networking.** The policy schema rejects `network: host`, which would bypass every 127.0.0.1 port binding.
- **No shared process namespace.** The policy schema requires `options.runtime.hostPidMode`, if set, to be false, so the nodes cannot see processes outside their containers.
- **No host directories in the cluster.** The policy schema allows only named Docker volumes, so no directory of the Mac is mounted into a node.

## Data volume

The local-path provisioner of k3s stores persistent-volume files under `/var/lib/rancher/k3s/storage` (the k3s v1.36.7 default, also set explicitly with `--default-local-storage-path`). That directory is the named Docker volume `nyc311-lakehouse-storage`, created by `make cluster` before the cluster.

What it achieves:

- The files of persistent volumes survive `make cluster-delete`, because k3d deletes only the volumes it created or labelled (`k3d.cluster`), and this one has neither.

What it does not achieve:

- The cluster datastore, with the PVC and PV objects and all Secrets, is in the node container and is deleted with the cluster. After `make cluster-delete` and `make cluster`, a new PVC gets a new directory (the default name contains the new PV name), so old data is **not** reattached automatically. The old directories stay in the volume until `make data-delete`.

Reattaching data after a rebuild will need, in #42 and #43:

- A StorageClass with a deterministic directory, for example the local-path parameter `pathPattern: "{{ .PVC.Namespace }}/{{ .PVC.Name }}/"` (supported by local-path-provisioner v0.0.37, the version in k3s v1.36.7), and `reclaimPolicy: Retain`, so that deleting a PVC does not delete its files. Alternatively, static PVs that point at known directories.
- Stable namespace and PVC names, managed by Terraform.
- Credentials that match the data. Passwords are generated by Terraform and stored in Secrets; if the Terraform state is lost, new passwords no longer match an old PostgreSQL data directory.

Trade-offs:

- Stale data can be reused when it should not be, for example a PostgreSQL data directory after a major version change, or data written by an older schema.
- The volume holds data that no running cluster references; `make data-delete` is the only cleanup.
- `make data-delete` deletes everything at once; there is no per-component cleanup.

## Port 8080

`127.0.0.1:8080` is published now on the k3d load balancer, because adding a port later means recreating the cluster. The load balancer forwards it to port 80 of the server node. With servicelb disabled, the ingress controller will receive this traffic through a `hostPort: 80` on the server node (k3s includes the CNI portmap plugin). Until an ingress controller exists, nothing answers on 127.0.0.1:8080.

## Schema validation

`k3d-v1alpha5.schema.json` is `pkg/config/v1alpha5/schema.json` from k3d tag v5.9.0, sha256 `fb1d8573831a3d160f135bb6a813c7bbea837d0901dcee58c209c22be4e8e6d8`, byte-identical to the schema embedded in the k3d v5.9.0 binary. `k3d cluster create` also validates against it.

The pre-commit hook that runs both schemas comes with #51. Until then, they can be checked by hand (uvx downloads check-jsonschema into the uv cache):

```bash
uvx --from 'check-jsonschema==0.40.0' check-jsonschema --schemafile infra/k3d/k3d-v1alpha5.schema.json infra/k3d/cluster.yaml
uvx --from 'check-jsonschema==0.40.0' check-jsonschema --schemafile infra/k3d/policy.schema.json infra/k3d/cluster.yaml
```

Expected: `ok -- validation done` for both.

## Manual verification

After `make cluster`, run these from the repository root. Expected results follow each block.

```bash
make cluster
```

Ends with one node `k3d-nyc311-lakehouse-server-0`, status `Ready`, version `v1.36.7+k3s1`.

```bash
docker ps --filter name=k3d-nyc311-lakehouse --format '{{.Names}}  {{.Ports}}'
lsof -nP -iTCP -sTCP:LISTEN -a -c com.docker
```

The load balancer `k3d-nyc311-lakehouse-serverlb` shows only `127.0.0.1:6550->6443/tcp` and `127.0.0.1:8080->80/tcp`; the server container shows no host ports. `lsof` lists only `127.0.0.1:6550` and `127.0.0.1:8080`, never `*:`, `0.0.0.0:` or `[::]:`.

```bash
curl -sk --max-time 3 "https://$(ipconfig getifaddr en0):6550/version"; echo "exit $?"
curl -s --max-time 3 "http://$(ipconfig getifaddr en0):8080/"; echo "exit $?"
```

Both print `exit 7` (connection refused on the LAN address). `ipconfig getifaddr en0` must print an address; on another interface, replace `en0`.

```bash
stat -f '%Sp %N' ~/.kube ~/.kube/nyc311-lakehouse
test -e ~/.kube/config && echo "EXISTS" || echo "no ~/.kube/config"
```

`drwx------` for `~/.kube`, `-rw-------` for the kubeconfig, and `no ~/.kube/config` (on a Mac where it did not exist before).

```bash
kubectl --kubeconfig ~/.kube/nyc311-lakehouse --context k3d-nyc311-lakehouse get nodes -o jsonpath='{.items[*].status.nodeInfo.architecture} {.items[*].status.nodeInfo.kubeletVersion}{"\n"}'
kubectl --kubeconfig ~/.kube/nyc311-lakehouse --context k3d-nyc311-lakehouse get pods -n kube-system
```

`arm64 v1.36.7+k3s1`. The pods `coredns`, `local-path-provisioner` and `metrics-server` are Running; there is no `traefik`, `svclb-` or `helm-install-traefik` pod.

```bash
docker exec k3d-nyc311-lakehouse-server-0 k3s secrets-encrypt status
```

`Encryption Status: Enabled`, `Current Rotation Stage: start`, `Server Encryption Hashes: All hashes match`, and one active key marked `*`.

```bash
docker volume inspect nyc311-lakehouse-storage --format '{{.Name}} {{json .Labels}}'
docker inspect k3d-nyc311-lakehouse-server-0 --format '{{range .Mounts}}{{.Type}} {{.Name}} {{.Destination}}{{println}}{{end}}'
```

The volume has only the label `nyc311-lakehouse.purpose=persistent-volumes` (no `k3d.cluster`), and the server mounts `volume nyc311-lakehouse-storage /var/lib/rancher/k3s/storage`.

```bash
docker inspect --format '{{.Name}} {{.Created}} {{.Config.Image}}' k3d-nyc311-lakehouse-server-0 k3d-nyc311-lakehouse-serverlb
make cluster
docker inspect --format '{{.Name}} {{.Created}} {{.Config.Image}}' k3d-nyc311-lakehouse-server-0 k3d-nyc311-lakehouse-serverlb
```

The second `make cluster` reports that the cluster exists and does not recreate it: both `inspect` runs show the same creation times. The images are the pinned references with `@sha256:`.

```bash
docker stats --no-stream --format '{{.Name}}  {{.CPUPerc}}  {{.MemUsage}}'
```

The idle baseline of the empty cluster; record it with the date as an observation for #50.
