# Live store runs

The `azure-live` cases in `packages/server/engine-mod/test/tests/azure.cpp`'s
companion `azure_live.cpp` drive the azure node against a **real** Azure Blob
endpoint over TLS, with its credential answered over the engine's own door.
They are opt-in: with `RR_LIVE_AZURITE` unset every case passes doing nothing,
so the ordinary gate is unaffected.

What they prove is the part no stand-in can: that the direct client, the
shared-key signing and the trust bundle work against something that answers
like Azure.

## The store

Azurite serves the Azure Blob API, over TLS with a certificate you give it.
Any TLS certificate for `127.0.0.1` will do; the CA that issued it is what the
connection names, which is the point of the TLS cases.

```sh
docker run -d --name bugs_azurite -p 127.0.0.1:11000:10000 \
  -v /c/tmp/bugs-live/certs:/certs \
  mcr.microsoft.com/azure-storage/azurite:latest \
  azurite-blob --blobHost 0.0.0.0 --blobPort 10000 \
  --cert /certs/cert.pem --key /certs/key.pem
```

## The account key

Azurite's development account is `devstoreaccount1`, and its key is published
by Microsoft: it is the same on every install and is not a secret. It is not in
this repository all the same, because it is shaped exactly like a real account
key and a repository should not hold a string a secret scanner cannot tell from
the genuine article. Take it from Azurite's own documentation, or from the
connection string Azurite prints when it starts, and pass it in the
environment.

## Seeding, and the run

`seed_azurite.py` creates the two containers the cases need - one the node
lists, one it does not - and writes the object the node reads. Standard library
only, signing SharedKey itself, so it adds no dependency to the test binary,
which links the engine and the nodes but not the Azure SDK.

```sh
cd dist/server
./engine.exe -I ../../nodes/test/live/seed_azurite.py \
  https://127.0.0.1:11000/devstoreaccount1 /c/tmp/bugs-live/certs/cert.pem "$KEY"

RR_LIVE_AZURITE=https://127.0.0.1:11000/devstoreaccount1 \
RR_LIVE_AZURITE_CA=/c/tmp/bugs-live/certs/cert.pem \
RR_LIVE_AZURITE_KEY="$KEY" \
  ./nodetest.exe "azure-live*"
```

The run leaves the store as it found it: the object the node writes is the
object the node deletes, so it can be run again without reseeding.
