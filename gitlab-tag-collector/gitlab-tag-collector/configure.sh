#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
umask 077
if [[ $(id -u) == 0 ]]; then echo 'Run as the non-root Docker user, not sudo.'; exit 1; fi
read -rp 'GitLab HTTPS root (without /api/v4): ' url
[[ $url =~ ^https://[a-zA-Z0-9._:/-]+$ && $url != */api/v4* ]] || { echo 'Invalid GitLab root'; exit 1; }
read -rp 'Local private IPv4 reachable from Prometheus: ' ip
[[ $ip =~ ^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.|127\.) && $ip =~ ^[0-9.]+$ ]] || { echo 'Expected a private or loopback IPv4 address'; exit 1; }
read -rsp 'GitLab read_api token (hidden): ' token
echo
[[ -n $token ]] || exit 1
mkdir -p data
chmod 700 data
printf '%s\n' "$token" > gitlab_token
unset token
printf 'RUN_UID=%s\nRUN_GID=%s\nGITLAB_URL=%s\nBIND_IP=%s\n' "$(id -u)" "$(id -g)" "$url" "$ip" > .env
chmod 600 gitlab_token .env
echo "Configured. Prometheus target: $ip:9427"
