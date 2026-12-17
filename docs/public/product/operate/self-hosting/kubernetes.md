---
title: Deploy on Kubernetes
sidebar_label: Kubernetes
description: "The repository ships a Helm chart for clustered deployments: a deployment, service, config and secret handling, HPA, and ingress, linted and validated in CI."
---

# Deploy on Kubernetes

The repository ships a Helm chart for clustered deployments at
[`deploy/helm/rocketride/`](https://github.com/rocketride-org/rocketride-server/tree/develop/deploy/helm/rocketride)
(a deployment, service, config/secret handling, HPA, and ingress), linted and
schema-validated in CI. The chart is not published to a chart registry:
install it from a checkout of the repository.

## Quickstart

```bash
git clone https://github.com/rocketride-org/rocketride-server.git
cd rocketride-server

# Preview what will be created
helm install rocketride deploy/helm/rocketride/ --values my-values.yaml --dry-run --debug

# Install
helm install rocketride deploy/helm/rocketride/ --values my-values.yaml
```

The chart refuses to render until credentials are configured. Set
`engine.secrets` or `engine.existingSecret` in your values file first (see
the table below).

Upgrades and removal are standard Helm (an upgrade replaces the pod: see
[What survives an upgrade](#what-survives-an-upgrade) first):

```bash
helm upgrade rocketride deploy/helm/rocketride/ --values my-values.yaml
helm uninstall rocketride
```

The chart deploys the same published engine image the
[Docker page](/operate/self-hosting/docker) documents
(`ghcr.io/rocketride-org/rocketride-engine`), serving the engine API on port 5565.

### Which image tag

With `engine.image.tag` empty the chart deploys the tag in its `appVersion`,
which is the server version of the checkout you install from (the `version`
in the repository's root `package.json`). A release publishes the engine
image under exactly that version and tags the source `server-v<version>`, so:

- **Released engine**: check out the release's tag
  (`git checkout server-v<version>`) and install from it. The chart and the image then
  match, and `engine.image.tag` can stay empty. Pinning it to the same
  version in your values file keeps a later `helm upgrade` from a newer
  checkout from changing the engine behind your back.
- **A branch between releases**: its `appVersion` names the next version,
  whose image is published only when that release is cut (a prerelease is
  published as `<version>-prerelease`). Set `engine.image.tag` to an image
  that exists for the engine you mean to run.

The chart and the engine change together: install a chart from the same
release as the engine image it deploys.

## The values that matter

| Value | What it does |
| --- | --- |
| `engine.image.repository` / `engine.image.tag` | Engine image; pin a version tag in production |
| `engine.env` | Plain environment for the pods (goes into a ConfigMap): log level, worker threads, and any non-secret engine settings |
| `engine.secrets` | Secret engine environment — rendered into a Kubernetes Secret. It holds the engine's own secrets (e.g. `RR_STORE_SECRET_KEY`, `RR_SIGNING_KEY`). No pipeline reads a value from it: nothing fills a `${...}` placeholder in a pipeline, a node's key is its connection, chosen in Settings > Agent Connections, and a node with no connection takes its key in its own setting |
| `engine.existingSecret` (+ `existingSecretChecksum`) | Use a secret you manage instead of chart-created; bump the checksum on rotation to force a rollout |
| `engine.store` | The account file store's volume when `engine.env` sets no `RR_STORE_URL`: mount path, and `persistence` for a PersistentVolumeClaim instead of an `emptyDir` (see [Where the engine writes](#where-the-engine-writes)) |
| `engine.resources` | Requests/limits (defaults: 250m/512Mi requested, 2 CPU/2Gi limit) |
| `engine.autoscaling` | Built-in HPA (off by default; CPU/memory targets) |
| `engine.gpu` | GPU requests plus GPU node selectors/tolerations |
| `ingress` | Expose the engine beyond the cluster, only behind TLS and auth |

Pods run hardened by default: non-root, read-only root filesystem, all
capabilities dropped.

## Example values files

Four ready-made examples under
[`deploy/helm/examples/`](https://github.com/rocketride-org/rocketride-server/tree/develop/deploy/helm/examples)
show the common setups:

- **`external-postgres.yaml`**: wire the engine to an external Postgres:

  ```bash
  helm install rocketride deploy/helm/rocketride/ -f deploy/helm/examples/external-postgres.yaml
  ```

- **`external-chroma.yaml`**: external Chroma vector store.
- **`gpu-values.yaml`**: GPU resource requests, node selection, tolerations.
- **`keda-gpu-scaling.yaml`**: autoscale GPU workloads with KEDA instead of
  the built-in HPA (CPU/memory HPA is a poor fit for GPU inference). Not a
  values file, a `ScaledObject` you `kubectl apply` alongside the release.

## Databases are external

The chart deliberately bundles no databases. Point pipelines at your own
Postgres, vector store, or graph database through `engine.env` /
`engine.secrets`; the [production topology page](/operate/self-hosting/production)
covers co-location and sizing.

## Health probes

The chart's readiness, liveness and startup probes call `/version` on 5565,
the engine's public health address: it is always registered and answers
without a key, as the image's own Docker healthcheck does. `helm test` curls
the same path through the service. (The engine starts its web server without
the standard endpoints, so `/ping` is not registered and answers 401: do not
point a probe at it.)

## Where the engine writes

The root filesystem is read-only, so every folder the engine writes at run
time is a volume of the pod: `/tmp` (the run-log spool, task homes),
`/opt/data` (task data), `/opt/rocketride/cache` (the install lock and
verdicts, seeded from the image), `/opt/rocketride/nodes` and
`/opt/rocketride/envs` (the nodes and packages of each run) and
`/home/rocketride` (the saved connections in `.rocketlib`, and the uv, pip
and model caches), each an `emptyDir`.

The run-log spool (`/tmp`, or the folder `RR_LOG_SPOOL_ROOT` names) must be
one pod's own, never a volume shared between containers or hosts: a starting
engine removes the spool folder of every engine process it cannot find
running, judged by process id in its own container, so it would remove the
unsent run-log segments of an engine running in another container.

The account file store gets a volume of its own. With no `RR_STORE_URL` in
`engine.env`, the chart mounts it at `engine.store.mountPath`
(`/var/lib/rocketride/store`) and sets `RR_STORE_URL` to
`filesystem:///var/lib/rocketride/store`, so a single-replica release may keep
this default filesystem store. By default the volume is an `emptyDir`: the
files in it are lost with the pod (deleted, evicted, rescheduled, or replaced
by an upgrade). To keep them, put the store on a PersistentVolumeClaim:

```yaml
engine:
  store:
    persistence:
      enabled: true
      size: 10Gi
      # storageClass: fast-ssd
      # existingClaim: my-claim
```

The created claim is kept on `helm uninstall`, and with persistence on the
Deployment uses the `Recreate` strategy, so a `ReadWriteOnce` claim is let go
before the new pod starts. More than one replica needs a shared store instead
(`s3://` or `azureblob://` in `engine.env.RR_STORE_URL`): the chart refuses to
render a multi-replica release on the filesystem store.

## What survives an upgrade

`helm upgrade` replaces the pod, and every `emptyDir` goes with it. What the
engine keeps, and where it is on this chart:

| What                                                                                            | Where in the pod                                                                         | Across `helm upgrade`                                                                                                                                                   |
| ----------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Account file store: what users and apps save (files, saved pipelines, published apps, run logs) | `engine.store.mountPath`, or the store `RR_STORE_URL` names                              | kept only on a PersistentVolumeClaim (`engine.store.persistence.enabled`) or an S3 or Azure Blob store; the default `emptyDir` is lost. Back up the claim or the bucket |
| Task data, every task's working folder                                                          | `/opt/data`                                                                              | lost: it is an `emptyDir`                                                                                                                                               |
| Saved connections (Settings > Agent Connections)                                                | `/home/rocketride/.rocketlib/credentials.json` and `credentials.key`, in the home folder | lost with the pod: the home folder is an `emptyDir`. Kept only on a volume of your own mounted at `/home/rocketride/.rocketlib` (below)                                 |
| Caches (packages, models)                                                                       | `/home/rocketride`                                                                       | lost, and filled again on first use                                                                                                                                     |

Turn on `engine.store.persistence` (or use an S3 or Azure Blob store) before
the first install you mean to keep: a store on the default `emptyDir` is gone
after the first upgrade.

The saved connections are written to the engine's home folder, which is an
`emptyDir`: they are lost with the pod (deleted, evicted, rescheduled, or
replaced by an upgrade), and with more than one replica each pod holds its
own. To keep them, mount a PersistentVolumeClaim you create at
`/home/rocketride/.rocketlib`, through `engine.volumes` and
`engine.volumeMounts`. The pod's `fsGroup` (1000) makes it writable by the
engine:

```yaml
engine:
  volumes:
    - name: connections
      persistentVolumeClaim:
        claimName: rocketride-connections
  volumeMounts:
    - name: connections
      mountPath: /home/rocketride/.rocketlib
```

A `ReadWriteOnce` claim attaches to one node, so the old pod must let go of it
before the new one starts. On the chart's own store (no `RR_STORE_URL` in
`engine.env`, no `engine.sharedStoreConfigured`), turn on
`engine.store.persistence` as well, which switches the Deployment to the
`Recreate` strategy. On an S3 or Azure Blob store the chart keeps the default
rolling update whatever `engine.store.persistence` says, and a new pod on
another node waits for the claim while the old one holds it. Scale the engine
to zero before each upgrade there
(`kubectl scale deployment <release fullname>-engine --replicas=0 -n <namespace>`),
then run `helm upgrade`, which sets `engine.replicaCount` back. With
`engine.autoscaling.enabled` the Deployment carries no replica count, so
`helm upgrade` leaves it at zero, and the autoscaler does not scale a
Deployment that is at zero: scale it back up yourself after the upgrade
(`kubectl scale deployment <release fullname>-engine --replicas=<engine.autoscaling.minReplicas> -n <namespace>`),
and the autoscaler takes over from there. Back up the claim, and keep
`credentials.json` and `credentials.key` together: one is unreadable without
the other.

## Next

- [Docker](/operate/self-hosting/docker): the image itself: tags, signing,
  persistence.
- [Production](/operate/self-hosting/production): topology and sizing.
- [Security](/operate/security): TLS, authentication, and exposure.
