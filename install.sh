#!/usr/bin/env bash
# Bootstrap for the public Unitok VDS release. Verify the pinned archive before installation.
set -euo pipefail
unitok_install() (
    set -euo pipefail
    umask 077
    local rev=2cdca325e4951314380aa536d23e2fb9398dae93
    local checksum=03934f570d5282c0c12b61cd1ff856456d59cc959fe4846ef307b5e7afbfc92c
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
