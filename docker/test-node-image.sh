#!/bin/sh
# Checks a node image as a task gets it, capabilities dropped, and that its
# wheel cache alone can serve the installs: they run with no network and
# UV_OFFLINE=1, which a task has only when its runtime's UV_OFFLINE setting is
# true, and that tiktoken's encodings load from the image with no network.
# Used by `container:test` and by the release workflow before the image is
# signed.
#
#   docker/test-node-image.sh <image> <seed nodes folder>
#
# The folder is the one the image's wheel cache was warmed from (the build's
# dist/server/seed/nodes). The image holds none of those nodes, so a node's file
# is installed with the node's folder mounted where a run that downloaded it
# has it, nodes/<name>/.
set -eu

usage='usage: test-node-image.sh <image> <seed nodes folder>'
image=${1:?$usage}
seed_nodes=$(cd "${2:?$usage}" && pwd)

run() {
    docker run --rm --pull never --cap-drop ALL "$@"
}

# The engine is non-dumpable (it needs the dropped capabilities a task has), and
# a task can write its data folder.
echo "Probing the engine in $image..."
run "$image" ./engine -c "
import os
assert os.stat('/proc/self/environ').st_uid == 0, 'engine is dumpable'
import tempfile
from ai.constants import CONST_TASK_DATA_PATH
tempfile.NamedTemporaryFile(dir=CONST_TASK_DATA_PATH).close()
print('image probe ok')
"

# The node of the seed folder a warmed file $1 belongs to; nothing for a file
# the image holds itself.
seed_node() {
    case "$1" in
        nodes/*/*)
            node=${1#nodes/}
            node=${node%%/*}
            if [ -d "$seed_nodes/$node" ]; then
                echo "$node"
            fi
            ;;
    esac
}

# Installs warmed file $1 with no network, laid out as a run has it: a node's file with the
# node's folder mounted read-only where a run that downloaded it has it. $2 is
# Python run after the install, in the same engine, with target_dir() imported.
# The rest of the arguments go to docker run. $prelude runs first in the engine.
prelude=''
install_offline() {
    req=$1
    after=$2
    shift 2
    node=$(seed_node "$req")
    if [ -n "$node" ]; then
        # A run resolves its nodes in a folder of its own, the node's folder named to the installer,
        # as the warm step resolved it; the node's file then installs into that folder
        run --network none -e UV_OFFLINE=1 "$@" -v "$seed_nodes/$node:/opt/rocketride/nodes/$node:ro" "$image" ./engine -c \
            "${prelude}import tempfile; from depends import depends, install_nodes, target_dir, use_environment, use_node_folders; use_environment(tempfile.mkdtemp()); use_node_folders(['nodes/$node']); install_nodes(); depends('$req')$after"
    else
        run --network none -e UV_OFFLINE=1 "$@" "$image" ./engine -c "${prelude}from depends import depends, target_dir; depends('$req')$after"
    fi
}

# Every requirement file the cache was warmed from must install with no network:
# a miss would reach for PyPI and fail. In production a miss is only slower, which
# is exactly why nothing else would notice one. The list is what the warm step
# wrote into the image, so new nodes are covered and files that never resolved
# (listed in the build log) are not expected to. A node's file is installed with
# that node alone beside the engine's own, so the engine compiles the constraints
# of that set first, as a run that uses that node does: from the cache too.
# shellcheck disable=SC2016 # expands inside the container, where the image sets it
warmed=$(run "$image" sh -c 'cat "$UV_CACHE_DIR/warmed.txt"')
if [ -z "$warmed" ]; then
    echo "FATAL: the image lists no warmed requirement files"
    exit 1
fi

total=0
missed=0
failed=''
# Installs each file of $1 offline, $prelude first
install_each_offline() {
    for req in $1; do
        total=$((total + 1))
        if ! out=$(install_offline "$req" '' 2>&1); then
            echo "  not from the cache: $req"
            # Its last lines say why: as a rule, the package uv found no wheel for
            printf '%s\n' "$out" | tail -n 15 | sed 's/^/    | /'
            missed=$((missed + 1))
            failed="$failed $req"
        fi
    done
}
install_each_offline "$warmed"

# A node that needs another version of one of the engine's packages resolves the
# engine's own files again. Without a model server that resolve asks for torch,
# whose CUDA packages the cache does not hold: the warm step lists such files in
# needs-network.txt, with those of a node that resolves only with torch left
# out. With one, the run leaves torch out and resolves from the cache: a task of
# a server started with --modelserver installs them offline.
# shellcheck disable=SC2016 # expands inside the container, where the image sets it
needs_network=$(run "$image" sh -c 'cat "$UV_CACHE_DIR/needs-network.txt"')
prelude="import sys; sys.argv.append('--modelserver=ws://model-server.invalid:5590'); "
install_each_offline "$needs_network"
prelude=''

if [ -n "$failed" ]; then
    echo "FATAL: $missed of $total requirement files did not install offline:"
    for req in $failed; do echo "  $req"; done
    echo "Rerun one for its whole output: docker run --rm --pull never --network none -e UV_OFFLINE=1 $image ./engine -c \"from depends import depends; depends('<file>')\""
    echo "For a node's file nodes/<name>/..., add: -v $seed_nodes/<name>:/opt/rocketride/nodes/<name>:ro, and run instead: \"import tempfile; from depends import depends, install_nodes, use_environment, use_node_folders; use_environment(tempfile.mkdtemp()); use_node_folders(['nodes/<name>']); install_nodes(); depends('<file>')\""
    echo "A file of needs-network.txt is installed with a model server: put \"import sys; sys.argv.append('--modelserver=ws://model-server.invalid:5590'); \" first."
    exit 1
fi

# A task runs as the engine's own uid in the image's group (the launcher's --user
# and --group-add), and that uid is not always 1000: whatever a run writes must
# be the group's to write, and an install must work as that uid. The file
# installed is the first of the engine's own.
echo "Probing $image as another uid in the image's group..."
first=''
for req in $warmed; do
    if [ -z "$(seed_node "$req")" ]; then
        first=$req
        break
    fi
done
if [ -z "$first" ]; then
    echo "FATAL: the image lists no warmed requirement file of the engine's own"
    exit 1
fi
run --user 4321:4321 --group-add 1000 --network none -e UV_OFFLINE=1 "$image" ./engine -c "
import os, sysconfig, tempfile
from ai.constants import CONST_TASK_DATA_PATH
for d in (CONST_TASK_DATA_PATH, os.environ['HOME'], os.environ['UV_CACHE_DIR'], os.environ['TIKTOKEN_CACHE_DIR'], 'cache', sysconfig.get_paths()['purelib']):
    tempfile.NamedTemporaryFile(dir=d).close()
# A launch's own folder is made under the engine's: envs/<launch id>
os.makedirs('envs', exist_ok=True)
os.rmdir(tempfile.mkdtemp(dir='envs'))
from depends import depends
depends('$first')
print('another uid writes what a run writes and installs $first')
"

# tiktoken's encodings ship in the image (TIKTOKEN_CACHE_DIR): every encoding
# tiktoken knows loads from there with no network, as a task's uid, with
# tiktoken installed from the cache as a run that uses the chunker installs it.
# A miss would reach for openaipublic.blob.core.windows.net, which a task's
# network may not reach.
echo "Loading tiktoken's encodings in $image with no network..."
chunker=nodes/chunker/requirements.txt
if ! printf '%s\n' "$warmed" | grep -qxF "$chunker"; then
    echo "FATAL: $chunker is not among the warmed requirement files, and nothing else installs tiktoken here"
    exit 1
fi
install_offline "$chunker" '
import sys
sys.path.insert(0, target_dir())
import tiktoken
names = tiktoken.list_encoding_names()
for name in names:
    tiktoken.get_encoding(name)
print("tiktoken loads %d encodings with no network: %s" % (len(names), ", ".join(names)))' \
    --user 4321:4321 --group-add 1000
echo "$image: engine probe passed, $total requirement files installed offline, another uid works, tiktoken's encodings load offline"
