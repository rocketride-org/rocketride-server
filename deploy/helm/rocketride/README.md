# RocketRide Helm Chart

Production-ready Helm chart for deploying the RocketRide data processing engine on Kubernetes.

## Prerequisites

- Kubernetes 1.25+
- Helm 3.10+
- An external PostgreSQL instance (or deploy one separately, see `examples/`)

## Quick Start

```bash
# Add no repository needed — install directly from the source
helm install rocketride deploy/helm/rocketride/

# With custom values
helm install rocketride deploy/helm/rocketride/ --values my-values.yaml

# Dry-run to preview manifests
helm install rocketride deploy/helm/rocketride/ --dry-run --debug
```

The default engine image tag is the chart's `appVersion`, the server version of
the checkout (the root `package.json` `version`), which a release publishes the
image under. Install from the release tag of the engine you run
(`git checkout server-v<version>`); from a branch between releases, set
`engine.image.tag` to an image that exists.

## Upgrade

```bash
helm upgrade rocketride deploy/helm/rocketride/ --values my-values.yaml
```

An upgrade replaces the pod, and every `emptyDir` with it: the account file
store survives only on a PersistentVolumeClaim (`engine.store.persistence.enabled`)
or an S3 or Azure Blob store, task data (`/opt/data`) does not survive, and
neither do the saved connections (Settings > Agent Connections): they are in
`/home/rocketride/.rocketlib/credentials.json` and `credentials.key`, on the
`home` `emptyDir`, and are lost with the pod unless you mount a persistent
volume of your own at `/home/rocketride/.rocketlib` (`engine.volumes` and
`engine.volumeMounts`): a folder inside the claim that uid 1000 made with mode
700, never the claim's root, which the engine refuses. See "What survives an
upgrade" in the Kubernetes self-hosting docs for the setup.

## Uninstall

```bash
helm uninstall rocketride
# PVCs are not deleted automatically — remove manually if needed:
# kubectl delete pvc -l app.kubernetes.io/instance=rocketride
```

## Configuration

See [`values.yaml`](values.yaml) for the full list of configurable parameters with inline documentation.

Key parameters:

| Parameter                          | Default                     | Description                                                    |
| ---------------------------------- | --------------------------- | -------------------------------------------------------------- |
| `engine.replicaCount`              | `1`                         | Replica count (2+ requires a shared store — see HA Tuning)     |
| `engine.image.tag`                 | `""` (Chart appVersion)     | Engine image tag; appVersion is the checkout's server version  |
| `engine.resources`                 | see values.yaml             | CPU/memory requests and limits                                 |
| `engine.autoscaling.enabled`       | `false`                     | Enable HPA (also requires a shared store — see HA Tuning)      |
| `engine.env.RR_STORE_URL`          | the store volume            | Shared file store backend; required before scaling past 1 pod  |
| `engine.sharedStoreConfigured`     | `false`                     | Acknowledge `RR_STORE_URL` injected outside the chart's view   |
| `engine.store.mountPath`           | `/var/lib/rocketride/store` | Store volume mount; `RR_STORE_URL` is `filesystem://` + this   |
| `engine.store.persistence.enabled` | `false` (emptyDir)          | Keep the store volume on a PersistentVolumeClaim               |
| `engine.service.sessionAffinity`   | `None`                      | Set `ClientIP` to pin a client to one pod (stopgap, not a fix) |
| `engine.existingSecret`            | `""`                        | Name of a pre-existing Secret                                  |
| `engine.existingSecretChecksum`    | `""`                        | Manual rollout bump for external secret rotation               |
| `ingress.enabled`                  | `false`                     | Expose engine via Ingress                                      |

## Managing Secrets

These are the engine's own settings (its store, database and signing keys). A model provider's API key is not one of
them: it belongs in a connection (Agent Connections). A bare provider variable such as `OPENAI_API_KEY` set here never
reaches a pipeline.

**Development**: set `engine.secrets` in your values file:

```yaml
engine:
  secrets:
    RR_APIKEY: 'a-long-random-value'
    RR_STORE_SECRET_KEY: '{"access_key_id": "...", "secret_access_key": "..."}'
    POSTGRES_PASSWORD: 'my-password'
```

`RR_APIKEY` is required: the engine listens on all interfaces in the pod and refuses to start without it. Clients send the same value as `ROCKETRIDE_APIKEY`. With `engine.existingSecret`, put `RR_APIKEY` in that Secret.

**Production (recommended)**: use `engine.existingSecret` to reference a Secret you manage externally (Vault, AWS Secrets Manager, Sealed Secrets, etc.):

```yaml
engine:
  existingSecret: 'rocketride-credentials'
  existingSecretChecksum: '2026-04-09-rotation-1'
```

The chart will mount the named Secret as environment variables and will not create its own Secret resource. For chart-managed secrets (`engine.secrets`), the pod checksum changes automatically when the rendered Secret changes. For externally managed secrets (`engine.existingSecret`), bump `engine.existingSecretChecksum` when the external Secret rotates to force a rollout.

## Examples

Pre-built value overlays are in [`../examples/`](../examples/):

| File                     | Purpose                                               |
| ------------------------ | ----------------------------------------------------- |
| `external-postgres.yaml` | Connect to an external PostgreSQL / pgvector instance |
| `external-chroma.yaml`   | Connect to an external ChromaDB instance              |
| `gpu-values.yaml`        | Enable GPU resource requests (NVIDIA)                 |
| `keda-gpu-scaling.yaml`  | KEDA-based autoscaling for GPU inference workloads    |

Apply an example overlay:

```bash
helm install rocketride deploy/helm/rocketride/ -f deploy/helm/examples/external-postgres.yaml
```

## HA Tuning

**Scaling out requires a shared file store first.** The engine is not stateless: with `RR_STORE_URL` unset in `engine.env` it keeps account files on the pod's own store volume (`engine.store`), so every pod would hold its own private copy — a file written through one pod is absent when the next request lands on another. On that same backend the engine signs its download URLs itself, and with no `RR_SIGNING_KEY` set each engine process draws its own random key, so signed download URLs issued by one pod return 401 on every other.

Point `RR_STORE_URL` at `s3://` or `azureblob://` (the engine also accepts `azure://` as an alias for the latter) and both problems go away at once: those backends are shared by construction and presign natively, so no signing key is involved. The chart **refuses to render** a multi-replica release without one.

For production high-availability deployments:

```yaml
engine:
  replicaCount: 2 # minimum for HA; use autoscaling for dynamic scaling
  autoscaling:
    enabled: true
    minReplicas: 2
    maxReplicas: 10
  env:
    # Required before replicas > 1 — see above
    RR_STORE_URL: 's3://my-bucket/rocketride'
  secrets:
    RR_STORE_SECRET_KEY: '{"access_key_id": "...", "secret_access_key": "..."}'
  affinity:
    podAntiAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:
        - labelSelector:
            matchLabels:
              app.kubernetes.io/name: rocketride
          topologyKey: kubernetes.io/hostname
```

If `RR_STORE_URL` reaches the pods from outside this chart (for example through `engine.existingSecret`, whose contents the chart cannot read), set `engine.sharedStoreConfigured: true` to acknowledge it and allow the render.

### Staying on the filesystem backend

A single-replica deployment may keep the default filesystem store: with no `RR_STORE_URL` in `engine.env`, the chart mounts a store volume at `engine.store.mountPath` and sets `RR_STORE_URL=filesystem://<mountPath>`. Two things to know:

- Set `engine.secrets.RR_SIGNING_KEY` explicitly. Without it the engine generates an ephemeral key at startup (there is no built-in default key) and logs one line saying so; every download URL it has handed out stops verifying as soon as the pod restarts.
- By default the store volume is an `emptyDir`: its files survive a container restart but are lost with the pod (deleted, evicted or rescheduled, and on every upgrade that replaces it). Set `engine.store.persistence.enabled: true` to keep them on a PersistentVolumeClaim the chart creates (`size`, `storageClass`, `accessModes`), or name your own with `existingClaim`. The created claim is kept on `helm uninstall`. With persistence on, the Deployment uses the `Recreate` strategy, so a `ReadWriteOnce` claim is released before the new pod starts.

The root filesystem stays read-only. Besides the store, the engine writes to `/tmp` (run-log spool, task homes), `/opt/data` (task data), `/opt/rocketride/cache` (install lock and verdicts, seeded from the image), `/opt/rocketride/nodes` and `/opt/rocketride/envs` (the nodes and packages of each run) and `/home/rocketride` (the saved connections in `.rocketlib`, and the uv, pip and model caches): each is an `emptyDir`. The saved connections are lost with the pod unless a persistent volume is mounted at `/home/rocketride/.rocketlib`, set up as "Upgrade" above says; with more than one replica each pod holds its own.

`engine.service.sessionAffinity: ClientIP` pins a client to one pod, which is a stopgap for a filesystem-backed deployment — it does not make state shared, and it does not survive rescheduling.

## Architecture

See [`../ARCHITECTURE.md`](../ARCHITECTURE.md) for a full description of the chart structure, design decisions, and extension points.

## Helm Test

```bash
helm test rocketride
```

Runs a connectivity pod that curls the readiness probe's path (`/version` by default) on the engine service to verify it is reachable.

## Health probes

The readiness, liveness and startup probes ask `/version`: the engine's public health address, which answers without a key. The server starts without the standard endpoints, so `/ping` is not registered and answers 401.
