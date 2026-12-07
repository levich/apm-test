#!/bin/sh
# Variant C: always retain compose.local.yaml and its named data volume.
set -eu
exec sh "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/update.sh" --variant c "$@"
