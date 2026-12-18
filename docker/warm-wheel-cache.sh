#!/bin/sh
# Warms $UV_CACHE_DIR with the wheels a task run installs. Run inside the node
# image build, from /opt/rocketride:
#
#   warm-wheel-cache <seed nodes folder>
#
# The folder holds one folder per node a run can download from the server (the
# build's dist/server/seed/nodes). The image holds none of them; this script
# reads them and leaves nothing of them behind.
#
# The resolution is the engine's own: depends() compiles the requirement files
# under the engine folder (its baseline, ai's, rocketlib's and those of the node
# folders in nodes/) into cache/constraints.txt and installs each file against
# it, with the overrides and excludes it computes. This script installs each
# file the same way, into a throwaway --target instead of site-packages, so the
# cache holds exactly what a run asks for:
#
# - The engine's own files (the baseline, ai's, the nodes the image holds)
#   against the constraints the image ships.
# - Each node of the folder on its own, as a run that uses that node alone gets
#   it: the node's folder is put in nodes/ and resolved in a run folder of its
#   own (under the engine's versions, or with the engine's files when the node
#   needs another version of one), and the node's files install against that
#   result. The folder goes again after, and the image keeps the constraints it
#   shipped with.
# - A node that needs another version of one of the engine's packages is
#   resolved together with the engine's own files, and so is a run that uses it.
#   Without a model server that resolve asks for torch at the build the engine
#   pins, and on Linux uv does not resolve torch's CUDA packages from this
#   cache (with torch 2.10.0+cu128: cuda-bindings): such a run resolves with the
#   network. With one, torch is left out of it, and the run resolves
#   from the cache: such a node is resolved that way here too, what that
#   resolve moves of the engine's packages installed, and its files installed
#   against that result, so the cache holds what such a run installs. Their
#   files are listed in $UV_CACHE_DIR/needs-network.txt instead of warmed.txt,
#   so the offline test installs them with a model server. So are the files of
#   a node that resolves only with torch left out (it conflicts with torch
#   alone): they are warmed against that resolve alone.
#
# - The engine is the interpreter: cp312 / manylinux wheels for this glibc.
# - No local inference runtime: torch and onnxruntime. The run never installs
#   them (the model server does inference); torch's CUDA build alone is
#   gigabytes, and onnxruntime-gpu, the one depends() installs on Linux, is
#   430 MB of CUDA kernels for a container without a GPU. Excluded transitively
#   too.
# - Best effort: a file that does not resolve here does not install at run time
#   either, and neither does a node whose files cannot be compiled with the
#   engine's. Each one is listed at the end.
# - Each file is also resolved with them allowed. A file that needs one goes to
#   $UV_CACHE_DIR/needs-inference.txt and is only allowed where it is installed
#   without a model server (inference_allowed below); anywhere else every run
#   would download it, and the build fails. The rest go to
#   $UV_CACHE_DIR/warmed.txt: what the cache promises, and what
#   test-node-image.sh installs offline. A node's file is listed where a run that
#   downloaded the node has it, nodes/<name>/. A resolution that fails says
#   nothing about them: it is tried again, and if it keeps failing the build
#   stops.
set -eu

seed_nodes=${1:?usage: warm-wheel-cache <seed nodes folder>}
if [ ! -d "$seed_nodes" ]; then
    echo "FATAL: $seed_nodes is not a folder."
    exit 1
fi

# Files that may need torch or onnxruntime: installed only without a model
# server, where the run does its own inference (rocketride-server#2443).
inference_allowed() {
    case "$1" in
        ai/common/models/*) return 0 ;;                       # model loaders: local path only
        nodes/audio_tts/requirements.txt) return 0 ;;         # depends() only without a model server
        nodes/anonymize/requirements.txt) return 0 ;;         # never installed by the node: GLiNER comes through ai.common.models
        nodes/audio_transcribe/requirements.txt) return 0 ;;  # never installed by the node: Whisper comes through ai.common.models
    esac
    return 1
}

# Prints what installing $1 into $2 would add with torch and onnxruntime
# allowed; the rest of the arguments are uv's. Three tries: a plan uv could not
# make (PyPI out of reach, say) would read as "neither" and promise an install
# the cache cannot serve offline.
plan_with_inference() {
    plan_req=$1
    plan_target=$2
    shift 2
    for attempt in 1 2 3; do
        if plan=$(./bin/uv pip install --dry-run \
                -r "$plan_req" \
                "$@" \
                --python ./engine \
                --target "$plan_target" \
                --index-strategy unsafe-best-match \
                --no-build-isolation \
                --excludes "$engine_excludes" 2>&1); then
            printf '%s\n' "$plan"
            return 0
        fi
        if [ "$attempt" -lt 3 ]; then
            sleep 10
        fi
    done
    printf '%s\n' "$plan"
    return 1
}

# The engine resolves its own set: cache/constraints.txt and
# cache/overrides-combined.txt. engine-base already did it while installing the
# baseline, so this finds the set unchanged and returns.
./engine -c "from depends import ensure_constraints; ensure_constraints()"

# The excludes file depends() passes to every install (uv; onnxruntime on Linux).
engine_excludes=$(./engine -c "from depends import _write_excludes_file; print(_write_excludes_file())" | tail -n 1)

constraints=cache/constraints.txt
overrides=cache/overrides-combined.txt
if [ ! -s "$constraints" ]; then
    echo "FATAL: the engine produced no $constraints."
    exit 1
fi

excludes=$(mktemp)
cat "$engine_excludes" > "$excludes"
printf 'torch\ntorchvision\ntorchaudio\nonnxruntime\nonnxruntime-gpu\n' >> "$excludes"

# The engine's cache as the image ships it. Each node below makes the engine
# compile the constraints of a larger set; this is put back after the last one.
shipped=$(mktemp -d)
cp -a cache "$shipped/cache"

total=0
failed=''
warmed=''
needs_inference=''
needs_network=''
forbidden=''
# Set while the files of a node a run resolves with the engine's own files again are warmed: its
# resolve moved one of the engine's packages, or it resolves only under a model server
online=''

# Installs requirement file $2 into folder $1 the way a run does, with the
# rest of the arguments (its constraints and overrides).
uv_install() {
    install_target=$1
    install_req=$2
    shift 2
    ./bin/uv pip install --quiet \
        -r "$install_req" \
        "$@" \
        --python ./engine \
        --target "$install_target" \
        --index-strategy unsafe-best-match \
        --no-build-isolation \
        --excludes "$excludes"
}

# Installs requirement file $1 (a path under /opt/rocketride) the way a run
# does, against the constraints the engine compiled last, and lists it.
warm() {
    req=$1
    set -- -c "$constraints"
    if [ -s "$overrides" ]; then
        set -- "$@" --override "$overrides"
    fi
    total=$((total + 1))
    target=$(mktemp -d)
    if ! uv_install "$target" "$req" "$@"; then
        failed="$failed $req"
    elif ! plan=$(plan_with_inference "$req" "$target" "$@"); then
        echo "FATAL: could not tell whether $req needs torch or onnxruntime; uv failed 3 times:"
        printf '%s\n' "$plan" | tail -n 20
        rm -rf "$target" "$excludes" "$shipped"
        exit 1
    elif printf '%s\n' "$plan" | grep -qE '^ \+ (torch|onnxruntime|onnxruntime-gpu)=='; then
        needs_inference="$needs_inference $req"
        inference_allowed "$req" || forbidden="$forbidden $req"
    elif [ -n "$online" ]; then
        needs_network="$needs_network $req"
    else
        warmed="$warmed $req"
    fi
    rm -rf "$target"
}

# The engine's own files: its baseline at the root, ai's, and those of the
# nodes the image holds.
for req in $({ find . -maxdepth 1 -name 'requirement*.txt' -type f | sed 's|^\./||'; find ai nodes -name 'requirement*.txt' -type f; } | sort); do
    case "$req" in
        ai/common/torch/*) continue ;;
    esac
    warm "$req"
done

# Resolves node $2 of nodes/ in run folder $1 as a run that uses that node
# alone resolves it, under a model server when $3 is one's address, and prints
# MOVED=<how many of the engine's packages the resolve moved>. Under a model
# server it also installs, as such a run does before anything else, what the
# resolve moved of the engine's packages, into the run folder: the cache holds
# those wheels too. A resolve that fails because the node cannot be installed
# with the engine's packages (the installer names it) prints CONFLICT=1 first.
model_server=ws://model-server.invalid:5590
resolve_node() {
    ./engine -c "
import sys
if sys.argv[3]:
    sys.argv.append('--modelserver=' + sys.argv[3])
from depends import RequirementsConflict, _base_constraints_path, _read_pins, ensure_constraints, install_nodes, use_environment, use_node_folders
use_environment(sys.argv[1])
use_node_folders([sys.argv[2]])
try:
    if sys.argv[3]:
        install_nodes()
    else:
        ensure_constraints()
except RequirementsConflict:
    print('CONFLICT=1', flush=True)
    raise
base = {name: version for name, version, _ in _read_pins(_base_constraints_path())[1]}
run = _read_pins(sys.argv[1] + '/cache/constraints.txt')[1]
print('MOVED=%d' % sum(1 for name, version, _ in run if version and name in base and base[name] != version))
" "$1" "nodes/$2" "${3:-}"
}

# A run of node $1 that moves one of the engine's packages, under a model
# server: resolved with torch left out, and its files $2 installed against that
# result, so what that resolve picks is in the cache too. Lists nothing: the
# files are listed as they were warmed without one. What fails here fails the
# offline test, which says why.
warm_with_model_server() {
    hosted_env=$(mktemp -d)
    if resolve_node "$hosted_env" "$1" "$model_server" >/dev/null; then
        set -- "$1" "$2" -c "$hosted_env/cache/constraints.txt"
        if [ -s "$hosted_env/cache/overrides-combined.txt" ]; then
            set -- "$@" --override "$hosted_env/cache/overrides-combined.txt"
        fi
        hosted_name=$1
        hosted_files=$2
        shift 2
        for file in $hosted_files; do
            target=$(mktemp -d)
            uv_install "$target" "nodes/$hosted_name/$file" "$@" ||
                echo "nodes/$hosted_name/$file did not install under a model server."
            rm -rf "$target"
        done
    else
        echo "nodes/$1 did not resolve under a model server, or what it moved did not install."
    fi
    rm -rf "$hosted_env"
}

# Each node of the seed folder, alone with the engine's own files.
for dir in "$seed_nodes"/*/; do
    [ -d "$dir" ] || continue
    name=$(basename "$dir")
    files=$(cd "$dir" && find . -name 'requirement*.txt' -type f | sed 's|^\./||' | sort)
    if [ -z "$files" ]; then
        continue
    fi
    if [ -e "nodes/$name" ]; then
        echo "FATAL: nodes/$name is in the image and in $seed_nodes."
        rm -rf "$excludes" "$shipped"
        exit 1
    fi
    # Writable whatever the modes it came with, so it can go again below
    cp -R "$dir" "nodes/$name"
    chmod -R u+w "nodes/$name"
    # Resolved as a run that uses this node resolves it: in a run folder of its own, the node named to
    # the installer, under the versions the engine's own set resolved to or, when the node needs another
    # version of one of those, together with the engine's own files. The files then install against the
    # constraints of that run folder. The MOVED= line is how many of the engine's packages the resolve
    # moved: with any, a run of this node resolves the engine's own set again, torch's pin among it
    # unless a model server is used (see needs-network.txt above). No such line: the resolve failed
    # Three tries, as in plan_with_inference: a resolve uv could not make (PyPI out of reach, say)
    # would read as a node that conflicts with the engine's packages or with torch
    for attempt in 1 2 3; do
        run_env=$(mktemp -d)
        moved=$(resolve_node "$run_env" "$name" | sed -n 's/^MOVED=//p' | tail -n 1) || true
        if [ -n "$moved" ] || [ "$attempt" -eq 3 ]; then
            break
        fi
        rm -rf "$run_env"
        sleep 10
    done
    hosted_only=''
    if [ -z "$moved" ]; then
        # That resolve holds torch at the engine's pin. Under a model server torch is left out, and a
        # node that conflicts with torch alone resolves there: its files are warmed against that resolve
        # and listed in needs-network.txt, which the offline test installs under a model server
        rm -rf "$run_env"
        run_env=$(mktemp -d)
        moved=$(resolve_node "$run_env" "$name" "$model_server" | sed -n 's/^MOVED=//p' | tail -n 1) || true
        if [ -n "$moved" ]; then
            # Once more with torch: one that resolves now (an outage ended meanwhile) is taken as it is.
            # Only a failure the installer calls a conflict makes the node one that conflicts with torch
            # alone; any other (the index of torch out of reach, say) leaves that question open
            plain_env=$(mktemp -d)
            plain_out=$(resolve_node "$plain_env" "$name") || true
            plain=$(printf '%s\n' "$plain_out" | sed -n 's/^MOVED=//p' | tail -n 1)
            if [ -n "$plain" ]; then
                rm -rf "$run_env"
                run_env=$plain_env
                moved=$plain
            elif printf '%s\n' "$plain_out" | grep -qx 'CONFLICT=1'; then
                rm -rf "$plain_env"
                echo "The requirements of $name resolve only under a model server (torch left out)."
                hosted_only=1
            else
                echo "FATAL: could not tell whether $name conflicts with torch: it resolves under a model server, and with torch it failed 4 times, for another reason than a conflict (its error is above)."
                rm -rf "$plain_env" "$run_env" "nodes/$name" "$excludes" "$shipped"
                exit 1
            fi
        fi
    fi
    if [ -n "$moved" ]; then
        constraints=$run_env/cache/constraints.txt
        overrides=$run_env/cache/overrides-combined.txt
        online=''
        if [ "$moved" != 0 ] || [ -n "$hosted_only" ]; then
            online=1
        fi
        for file in $files; do
            warm "nodes/$name/$file"
        done
        if [ -n "$online" ] && [ -z "$hosted_only" ]; then
            warm_with_model_server "$name" "$files"
        fi
        online=''
        constraints=cache/constraints.txt
        overrides=cache/overrides-combined.txt
    else
        echo "The requirements of $name do not resolve with the engine's, with a model server or without."
        for file in $files; do
            total=$((total + 1))
            failed="$failed nodes/$name/$file"
        done
    fi
    rm -rf "$run_env" "nodes/$name"
done
rm -f "$excludes"

# Put back as it ships: a run that adds no node compiles nothing. The install
# lock file the engine took above describes one process, so it goes, as in
# engine-base.
rm -rf cache
cp -a "$shipped/cache" cache
rm -rf "$shipped"
rm -f cache/install.lock

for req in $warmed; do echo "$req"; done > "$UV_CACHE_DIR/warmed.txt"
for req in $needs_inference; do echo "$req"; done > "$UV_CACHE_DIR/needs-inference.txt"
for req in $needs_network; do echo "$req"; done > "$UV_CACHE_DIR/needs-network.txt"

echo "Warmed from $total requirement files."
if [ -n "$failed" ]; then
    echo "Did not resolve (fails at run time too):"
    for req in $failed; do echo "  $req"; done
fi
if [ -n "$needs_inference" ]; then
    echo "Need torch or onnxruntime, not warmed (installed only without a model server):"
    for req in $needs_inference; do echo "  $req"; done
fi
if [ -n "$needs_network" ]; then
    echo "Need another version of one of the engine's packages, or resolve only with torch left out (their wheels are warmed for a run under a model server; a run without one resolves them with the network, or not at all):"
    for req in $needs_network; do echo "  $req"; done
fi
if [ -n "$forbidden" ]; then
    echo "FATAL: these requirement files pull torch or onnxruntime, and a run installs them even with a model server:"
    for req in $forbidden; do echo "  $req"; done
    echo "Drop the dependency that pulls it, or, if the file is installed only without a model server, add it to inference_allowed with the reason."
    exit 1
fi

# Fail closed on both: a declaration change must not bring them back unnoticed.
# Top level of each unpacked wheel only: other packages carry subpackages named
# torch (google-cloud-aiplatform does).
runtimes=$(find "$UV_CACHE_DIR/archive-v0" -mindepth 2 -maxdepth 2 -type d \( -name torch -o -name nvidia -o -name triton -o -name onnxruntime \) -print)
if [ -n "$runtimes" ]; then
    echo "FATAL: a local inference runtime reached the wheel cache:"
    echo "$runtimes" | head -20
    exit 1
fi

du -sh "$UV_CACHE_DIR"
