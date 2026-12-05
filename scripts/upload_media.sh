#!/usr/bin/env bash
# Upload the Pandit media (clips, posters, stills) to the public R2 media bucket.
#
#   scripts/upload_media.sh <bucket> <source-dir> [prefix]
#   e.g. scripts/upload_media.sh pooja-media ../free-pooja-web/public/media/v1 v1
#
# Every .mp4/.jpg/.png under <source-dir> goes to <prefix>/<relative path>, so the site
# (VITE_MEDIA_BASE_URL / MEDIA_BASE_URL = https://media.freepooja.me/v1) plays
# .../v1/clips/C_1_rest.mp4. Files are cached for a year: to change media, upload a
# new prefix (v2) and point the base URL at it instead of overwriting.
# Needs `npx wrangler login` on the account that owns the bucket.
set -euo pipefail

bucket="${1:?bucket name}"
src="${2:?source directory}"
prefix="${3:-v1}"
# "v1/" or "/v1" would upload to "v1//clips/..." or "/v1/...": trim the slashes.
while [ "${prefix%/}" != "$prefix" ]; do prefix="${prefix%/}"; done
while [ "${prefix#/}" != "$prefix" ]; do prefix="${prefix#/}"; done
[ -n "$prefix" ] || { echo "prefix must not be empty" >&2; exit 2; }

cd "$src"
find . -type f \( -iname '*.mp4' -o -iname '*.jpg' -o -iname '*.png' \) -print0 | sort -z |
  while IFS= read -r -d '' file; do
    case "$(printf '%s' "$file" | tr '[:upper:]' '[:lower:]')" in
      *.mp4) type=video/mp4 ;;
      *.jpg) type=image/jpeg ;;
      *.png) type=image/png ;;
    esac
    key="${prefix}/${file#./}"
    echo "uploading ${key}"
    npx wrangler r2 object put "${bucket}/${key}" \
      --remote \
      --file "$file" \
      --content-type "$type" \
      --cache-control "public, max-age=31536000, immutable" >/dev/null
  done
