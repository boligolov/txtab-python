#!/usr/bin/env bash
# Downloads the vocabularies of the specification to src/txtab/data/. They are not kept in this repository.
# From another address, such as a local copy of the site: scripts/fetch-spec.sh http://localhost:8000/spec
set -euo pipefail

url=${1:-https://texttables.dev/spec}
root=$(cd "$(dirname "$0")/.." && pwd)
dir=$root/src/txtab/data

mkdir -p "$dir"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for name in core extensions ddl; do
  curl -fsSL --retry 3 -o "$tmp/$name.json" "${url%/}/$name.json"
done
mv "$tmp"/*.json "$dir/" # only when all of them are here
echo "src/txtab/data: core.json, extensions.json, ddl.json from $url"
