#!/usr/bin/env bash
# Standalone Android SDK build. Run only after verifying the VDS deployment.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
: "${UNITOK_URL:?Missing public HTTPS origin}"
: "${UNITOK_SITE:?Missing deployment ID from /health}"
: "${ANDROID_JAR:?Path to platforms/android-35/android.jar}"
: "${BUILD_TOOLS:?Path to Android SDK build-tools/35.0.0}"
: "${UNITOK_KEYSTORE:?Absolute path to the private signing keystore}"
: "${UNITOK_KEY_PASS:?Provide signing password through the environment}"
: "${UNITOK_KEY_ALIAS:=unitok}"
if [[ ! -f "$UNITOK_KEYSTORE" ]]; then echo "Missing signing key" >&2; exit 1; fi
if [[ -n "${JAVA_HOME:-}" ]]; then export PATH="$JAVA_HOME/bin:$PATH"; fi
tempdir="$(mktemp -d)"
trap 'rm -rf -- "$tempdir"' EXIT
mkdir -p "$tempdir/gen" "$tempdir/classes" "$tempdir/dex" build
python3 - "$tempdir/gen/Server.java" <<'PY'
import os, re, sys, json
from urllib.parse import urlsplit
from pathlib import Path
origin=os.environ["UNITOK_URL"].rstrip("/")
site=os.environ["UNITOK_SITE"]
parsed=urlsplit(origin)
if not (re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?",origin)
        and parsed.hostname and (parsed.port is None or 1<=parsed.port<=65535)
        and re.fullmatch(r"[a-f0-9]{32}",site)):
    sys.exit("Invalid Unitok origin or site ID")
source="package app.stasya.unitok;\nfinal class Server {\n"
source+="  static final String ORIGIN = "+json.dumps(origin)+";\n"
source+="  static final String SITE = "+json.dumps(site)+";\n}\n"
Path(sys.argv[1]).write_text(source)
PY
"$BUILD_TOOLS/aapt2" compile --dir res -o "$tempdir/res.zip"
"$BUILD_TOOLS/aapt2" link -I "$ANDROID_JAR" --manifest AndroidManifest.xml \
  --java "$tempdir/gen" --min-sdk-version 29 --target-sdk-version 35 \
  -o "$tempdir/raw.apk" "$tempdir/res.zip"
javac --release 8 -encoding UTF-8 -classpath "$ANDROID_JAR" -d "$tempdir/classes" \
  "$tempdir/gen/Server.java" "$tempdir/gen/app/stasya/unitok/R.java" src/MainActivity.java
jar cf "$tempdir/app.jar" -C "$tempdir/classes" .
"$BUILD_TOOLS/d8" --release --min-api 29 --lib "$ANDROID_JAR" --output "$tempdir/dex" "$tempdir/app.jar"
(cd "$tempdir/dex" && zip -q -0 ../raw.apk classes*.dex)
"$BUILD_TOOLS/zipalign" -f -p 4 "$tempdir/raw.apk" "$tempdir/aligned.apk"
"$BUILD_TOOLS/apksigner" sign --ks "$UNITOK_KEYSTORE" --ks-key-alias "$UNITOK_KEY_ALIAS" \
  --ks-pass env:UNITOK_KEY_PASS --key-pass env:UNITOK_KEY_PASS \
  --v4-signing-enabled false --out build/Unitok.apk "$tempdir/aligned.apk"
"$BUILD_TOOLS/apksigner" verify --verbose --print-certs build/Unitok.apk
"$BUILD_TOOLS/zipalign" -c -p 4 build/Unitok.apk
sha256sum build/Unitok.apk
