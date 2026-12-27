#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
read -rp 'GitLab base URL (https://gitlab.example.com): ' gl
read -rp 'Prometheus URL accessible FROM Docker (http://192.168.1.10:9090): ' prom
read -rp 'Bind IP on Docker host [127.0.0.1]: ' ip
[[ $gl == https://* && $prom =~ ^https?:// && ! $gl$prom =~ [[:space:]\$\#\@] ]] || { echo 'Invalid URL; use HTTPS for GitLab and no embedded credentials.'; exit 1; }
read -rsp 'GitLab token (read_api): ' token
echo
[[ -n $token ]] || exit 1
uid=$(id -u); gid=$(id -g)
if [[ $uid == 0 ]]; then uid=65534; gid=65534; fi
printf '%s\n' "$token" > gitlab_token
unset token
chmod 600 gitlab_token
if [[ $(id -u) == 0 ]]; then chown "$uid:$gid" gitlab_token; fi
chmod 644 exporter.py
printf 'GITLAB_URL=%s\nPROM_URL=%s\nLISTEN_IP=%s\nLOCAL_UID=%s\nLOCAL_GID=%s\nLOOKBACK_SECONDS=86400\n' "${gl%/}" "${prom%/}" "${ip:-127.0.0.1}" "$uid" "$gid" > .env
echo 'Ready. Run: docker compose up -d --force-recreate'
