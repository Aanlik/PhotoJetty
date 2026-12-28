#!/bin/bash
set -eu
IFS= read -r slot < "${TRIM_APPDEST}/.pj-python-env"
[[ "$slot" =~ ^env\.[A-Za-z0-9]{8}$ ]]
printf '%s\n' "${TRIM_PKGVAR}/python-envs/$slot/bin/python"
