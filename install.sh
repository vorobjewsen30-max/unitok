#!/usr/bin/env bash
# Bootstrap for the public Unitok VDS release. Verify the pinned archive before installation.
set -euo pipefail
unitok_install() (
    set -euo pipefail
    umask 077
    local rev=6bff4e941dae51ab84d47dca02c0d2a3f0012e43
    local checksum=2114a011926f0b63bed2260f18d271a22bb3e2ee85db0c6296e553a80ee55bd8
    local work
    work="$(mktemp -d /tmp/unitok.XXXXXXXX)"
    trap 'rm -rf -- "$work"' EXIT
    cd "$work"
    echo UNITOK_STEP=FETCH_RELEASE
    curl -fsSL --proto '=https' --proto-redir '=https' --max-time 180 --retry 3 \
        "https://codeload.github.com/vorobjewsen30-max/unitok/tar.gz/$rev" -o unitok.tar.gz ||
        { echo UNITOK_STATUS=DOWNLOAD_FAILED; exit 1; }
    printf '%s  unitok.tar.gz\n' "$checksum" | sha256sum --check --status ||
        { echo UNITOK_STATUS=ARCHIVE_MISMATCH; exit 1; }
    tar -xzf unitok.tar.gz --strip-components=1 --no-same-owner
    echo "UNITOK_RELEASE=$rev"
    if [[ "${1-}" == "--verify-only" ]]; then
        bash -n deploy/install.sh
        echo UNITOK_STATUS=VERIFIED
    elif (( EUID == 0 )); then
        bash deploy/install.sh "$@"
    elif command -v sudo >/dev/null; then
        sudo -- bash "$work/deploy/install.sh" "$@"
    else
        echo UNITOK_STATUS=NEED_ROOT
        exit 1
    fi
)
unitok_install "$@"
