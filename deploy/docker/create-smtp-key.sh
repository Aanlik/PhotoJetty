#!/bin/sh
# Run in the compose directory as root on the Linux Docker host.
set -eu
umask 077
if [ -e smtp.key ] || [ -L smtp.key ]; then
    echo '已存在 smtp.key：未更改密钥。升级请继续使用原件。' >&2
    exit 1
fi
tmp=$(mktemp ./.smtp-key.XXXXXX)
trap 'rm -f "$tmp"' EXIT
head -c 32 /dev/urandom > "$tmp"
chown 1000:1000 "$tmp"
chmod 0400 "$tmp"
# Publish without replacing a key created since the initial check.
ln "$tmp" smtp.key
