#!/usr/bin/env bash
# Test the rendered nginx configuration with loopback only and a synthetic key.
set -euo pipefail

image="${1:-governed-ai-proxy}"
approval='strict_default|team-a|https://region.example.org:443/v1/chat/completions|model-1'
args=(--rm --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m
      --cap-drop ALL --security-opt no-new-privileges:true
      -e AI_REGION=strict_default -e AI_REGIONAL_DEPLOYMENT=team-a -e AI_REGIONAL_MODEL=model-1
      -e UPSTREAM_HOST=region.example.org -e ALLOWED_UPSTREAM_HOSTS=region.example.org
      -e UPSTREAM_API_KEY_FILE=/tmp/provider -e PROXY_RESOLVER=127.0.0.1 --entrypoint sh)
start='echo synthetic-test-only >/tmp/provider; exec /usr/local/bin/entrypoint.sh'

if output=$(timeout 10 docker run "${args[@]}" -e AI_REGIONAL_APPROVAL=invalid "$image" -c "$start" 2>&1); then
    echo "Proxy accepted mismatched approval" >&2
    exit 1
fi
grep -Fq 'regional destination does not match approval' <<< "$output"

id=$(docker run -d "${args[@]}" -e AI_REGIONAL_APPROVAL="$approval" "$image" -c "$start")
trap 'docker stop --time 2 "$id" >/dev/null' EXIT
for attempt in {1..10}; do
    if health=$(docker exec "$id" wget -Y off -S -O- http://127.0.0.1:8080/health 2>&1); then
        break
    fi
    sleep 1
done
grep -Fq "X-Governed-Route: $approval" <<< "$health"
if output=$(docker exec "$id" wget -Y off -S --header='X-Governed-Route: mismatch' \
        --post-data='{}' -O- http://127.0.0.1:8080/v1/chat/completions 2>&1); then
    echo "Proxy accepted mismatched route header" >&2
    exit 1
fi
grep -Fq '403 Forbidden' <<< "$output"
