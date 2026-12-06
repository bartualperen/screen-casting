#!/usr/bin/env bash
# Builds everything for a release into dist/:
#   screen-casting-<version>.apk        Android app (release; signed with your key if
#                                       SCREEN_CASTING_KEYSTORE_PROPERTIES points at it)
#   screen-casting_<version>_all.deb    PC app for Debian/Ubuntu
#   screen-casting-<version>.tar.gz     source, for ./install.sh on other distributions
#   SHA256SUMS
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$HERE/host/screencasting/__init__.py")
APP_VERSION=$(sed -n 's/.*versionName = "\(.*\)"/\1/p' "$HERE/android/app/build.gradle.kts")
if [ "$VERSION" != "$APP_VERSION" ]; then
  echo "version mismatch: host $VERSION, Android $APP_VERSION" >&2
  exit 1
fi
OUT="$HERE/dist"
rm -rf "$OUT"
mkdir -p "$OUT"

(cd "$HERE/host" && python3 -m pytest -q tests)

# Gradle 8.14 needs JDK 17-24
jdk=$(ls -d /usr/lib/jvm/java-21-openjdk-* /usr/lib/jvm/java-17-openjdk-* 2>/dev/null | head -1 || true)
[ -n "${SCREEN_CASTING_KEYSTORE_PROPERTIES:-}" ] || echo "note: no release key configured, the APK gets the debug signature" >&2
(cd "$HERE/android" && env ${jdk:+JAVA_HOME=$jdk} ./gradlew -q clean assembleRelease)
cp "$HERE/android/app/build/outputs/apk/release/app-release.apk" "$OUT/screen-casting-$VERSION.apk"

"$HERE/packaging/build-deb.sh" >/dev/null
git -C "$HERE" archive --format=tar.gz --prefix="screen-casting-$VERSION/" -o "$OUT/screen-casting-$VERSION.tar.gz" HEAD

(cd "$OUT" && sha256sum -- * > SHA256SUMS)
ls -la "$OUT"
