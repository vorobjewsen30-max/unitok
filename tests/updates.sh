#!/usr/bin/env bash
# Verify a published channel using the original distribution certificate. No private material.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${BUILD_TOOLS:?Path to Android SDK build-tools}"
if [[ -n "${JAVA_HOME:-}" ]]; then export PATH="$JAVA_HOME/bin:$PATH"; fi
channel="${1:-releases/android}"
tempdir=$(mktemp -d)
trap 'rm -rf -- "$tempdir"' EXIT
cert=daf408e5971e010002c0d9be023160e0c33859e99989daa744f570e9af98d947
origin=https://unitok.stasyanet.ru
site=bfb0793351b1eee0a01a785764c6c2c0
version=$(sed -n '6p' "$channel/stable.txt")
[[ $version =~ ^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$ ]]
apk="$channel/Unitok-$version.apk"
"$BUILD_TOOLS/apksigner" verify --verbose --print-certs "$apk" > "$tempdir/info"
grep -Fx "Signer #1 certificate SHA-256 digest: $cert" "$tempdir/info"
grep -Fx "Number of signers: 1" "$tempdir/info"
"$BUILD_TOOLS/zipalign" -c -p 4 "$apk"
code=$(sed -n '5p' "$channel/stable.txt")
"$BUILD_TOOLS/aapt" dump badging "$apk" | grep -F "package: name='app.stasya.unitok' versionCode='$code' versionName='$version' "
unzip -p "$apk" META-INF/UNITOK.RSA | openssl pkcs7 -inform DER -print_certs -out "$tempdir/cert.pem"
[[ $(openssl x509 -in "$tempdir/cert.pem" -outform DER | sha256sum | cut -d' ' -f1) == "$cert" ]]
javac -encoding UTF-8 -d "$tempdir" android/src/Release.java tests/ReleaseTest.java
java -cp "$tempdir" app.stasya.unitok.ReleaseTest "$channel" "$tempdir/cert.pem" "$origin" "$site"
