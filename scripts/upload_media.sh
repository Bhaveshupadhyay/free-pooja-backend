#!/usr/bin/env bash
# Upload the Pandit videos to the public media bucket on Cloudflare R2.
#
#   scripts/upload_media.sh <bucket> <source-dir> [asset-version]
#   e.g. scripts/upload_media.sh pooja-media ~/Downloads/pandit/video/lipsync 1
#
# Every .mp4 under <source-dir> goes to v<asset-version>/<relative path>, so the site
# plays {MEDIA_BASE_URL}/v1/C_1_rest.mp4. Files are cached for a year: to change a
# video, upload under a new version and bump ASSET_VERSION instead of overwriting.
# Needs `npx wrangler login` with R2 access (R2 must be enabled on the account).
set -euo pipefail

bucket="${1:?bucket name}"
src="${2:?source directory}"
version="${3:-1}"

cd "$src"
find . -type f -iname '*.mp4' -print0 | sort -z | while IFS= read -r -d '' file; do
  key="v${version}/${file#./}"
  echo "uploading ${key}"
  npx wrangler r2 object put "${bucket}/${key}" \
    --remote \
    --file "$file" \
    --content-type video/mp4 \
    --cache-control "public, max-age=31536000, immutable"
done
