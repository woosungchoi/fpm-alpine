#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_REF" == refs/heads/main && "$GITHUB_EVENT_NAME" == workflow_dispatch ]]
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export REGISTRY_AUTH_FILE="$tmp/auth.json"
layout="$tmp/layout"
for arch in amd64 arm64; do
  input="artifacts/php86-$arch"
  digest="$(jq -er --arg p "linux/$arch" 'select(.status=="success" and .first.platform==$p) | .first.manifestDigest' "$input/repro.json")"
  skopeo copy --preserve-digests "oci-archive:$input/first.tar" "oci:$layout:$arch"
  manifest="$layout/blobs/sha256/${digest#sha256:}"
  test "sha256:$(sha256sum "$manifest" | cut -d' ' -f1)" = "$digest"
  jq -e --arg d "$digest" --arg a "$arch" \
    '.manifests[] | select(.digest==$d and .annotations["org.opencontainers.image.ref.name"]==$a)
     | del(.annotations) | .platform={os:"linux", architecture:$a}' "$layout/index.json" > "$tmp/$arch.json"
done
media=application/vnd.oci.image.index.v1+json
jq -cs --arg m "$media" '{schemaVersion:2,mediaType:$m,manifests:.}' "$tmp"/{amd64,arm64}.json > "$tmp/index"
hash="$(sha256sum "$tmp/index" | cut -d' ' -f1)"
cp "$tmp/index" "$layout/blobs/sha256/$hash"
jq -n --arg m "$media" --arg d "sha256:$hash" --argjson s "$(stat -c%s "$tmp/index")" \
  '{schemaVersion:2,manifests:[{mediaType:$m,digest:$d,size:$s,annotations:{"org.opencontainers.image.ref.name":"8.6"}}]}' > "$layout/index.json"
skopeo inspect --raw "oci:$layout:8.6" | cmp - "$tmp/index"
printf '%s' "$GH_TOKEN" | skopeo login --username "$GITHUB_ACTOR" --password-stdin ghcr.io
printf '%s' "$DOCKERHUB_TOKEN" | skopeo login --username "$DOCKERHUB_USERNAME" --password-stdin docker.io
for registry in ghcr.io docker.io; do
  ref="docker://$registry/woosungchoi/fpm-alpine:8.6"
  skopeo copy --all --preserve-digests --retry-times 3 "oci:$layout:8.6" "$ref"
  skopeo inspect --retry-times 3 --raw "$ref" | cmp - "$tmp/index"
  echo "Verified $ref sha256:$hash" | tee -a "$GITHUB_STEP_SUMMARY"
done
