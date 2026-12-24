#!/usr/bin/env sh
# Prints VERSION with the patch number raised by one: the version of the second, test-only build that the upgrade
# check installs over the first. Never released.
echo "$1" | awk -F. '{ printf "%s.%s.%d\n", $1, $2, $3 + 1 }'
