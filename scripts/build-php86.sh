#!/usr/bin/env bash
set -euo pipefail
arch="${1:?native arch required}"
case "$arch:$(uname -m)" in
  amd64:x86_64|arm64:aarch64) ;;
  *) echo "native runner required" >&2; exit 64 ;;
esac

set -a
# shellcheck disable=SC1091
source build/php86.env
set +a
export EXPECTED_PLATFORM="linux/$arch"
epoch="$(git log -1 --format=%ct)"
args=(--build-arg "SOURCE_DATE_EPOCH=$epoch"
      --build-arg "OCI_REVISION=$(git rev-parse HEAD)"
      --build-arg "OCI_SOURCE=https://github.com/woosungchoi/fpm-alpine"
      --build-arg "OCI_VERSION=$EXPECTED_PHP_PATCH"
      --build-arg "OCI_CREATED=$(date -u -d "@$epoch" +%FT%TZ)")
for name in PHP_BASE_IMAGE {IMAGICK,REDIS,APCU}_{URL,SHA256}; do
  args+=(--build-arg "$name=${!name}")
done
mkdir -p release
for build in first second; do
  docker buildx build --platform "$EXPECTED_PLATFORM" --no-cache \
    --provenance=false --sbom=false "${args[@]}" \
    --output "type=oci,dest=release/$build.tar,rewrite-timestamp=true" - < Dockerfile
done
./scripts/verify-local-reproducibility.sh release/{first.tar,second.tar,repro.json} "$EXPECTED_PLATFORM"
image="fpm-alpine:smoke-8.6-$arch"
skopeo copy oci-archive:release/first.tar "docker-daemon:$image"
# Docker may address imported OCI images by a translated manifest digest.
config="$(jq -er .first.configDigest release/repro.json)"
tar -xOf release/first.tar "blobs/sha256/${config#sha256:}" | jq -c '.rootfs.diff_ids' > release/layers.json
docker image inspect "$image" | jq -c '.[0].RootFS.Layers' | cmp - release/layers.json
./scripts/smoke-test-image.sh "$image" 8.6 "$EXPECTED_PLATFORM"
./tests/test_fpm_runtime_mutations.sh "$image"
./scripts/scan-local-image.sh "$image" scan-reports "$EXPECTED_PLATFORM"
