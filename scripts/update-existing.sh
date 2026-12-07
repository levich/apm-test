#!/bin/sh
# Variant B: containers plus the host agent/watchdog; system Angie stays running.
set -eu
exec sh "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/update.sh" --variant b "$@"
