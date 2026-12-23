#!/bin/sh
# Render nginx.conf from mounted provider secret file and start nginx.
# The API key is read directly from UPSTREAM_API_KEY_FILE inside awk and never
# exported into any environment variable or command argument.
set -eu

TEMPLATE="/etc/nginx/nginx.conf.template"
OUT_CONF="/tmp/nginx.conf"

UPSTREAM_HOST="${UPSTREAM_HOST:-}"
ALLOWED_UPSTREAM_HOSTS="${ALLOWED_UPSTREAM_HOSTS:-}"
UPSTREAM_PORT="${UPSTREAM_PORT:-443}"
LISTEN_PORT="${LISTEN_PORT:-8080}"
KEY_FILE="${UPSTREAM_API_KEY_FILE:-/run/secrets/ai_provider_key}"

if [ -z "$UPSTREAM_HOST" ] || [ -z "$ALLOWED_UPSTREAM_HOSTS" ]; then
    echo "egress-proxy: UPSTREAM_HOST and ALLOWED_UPSTREAM_HOSTS must both be set" >&2
    exit 1
fi

if ! printf '%s' "$UPSTREAM_HOST" | grep -Eq '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$'; then
    echo "egress-proxy: invalid UPSTREAM_HOST" >&2
    exit 1
fi

host_allowed=0
old_ifs="$IFS"
IFS=","
for allowed in $ALLOWED_UPSTREAM_HOSTS; do
    trimmed="$(printf '%s' "$allowed" | tr -d ' \t')"
    if [ "$trimmed" = "$UPSTREAM_HOST" ]; then
        host_allowed=1
        break
    fi
done
IFS="$old_ifs"

if [ "$host_allowed" -ne 1 ]; then
    echo "egress-proxy: UPSTREAM_HOST is not in ALLOWED_UPSTREAM_HOSTS" >&2
    exit 1
fi

case "$UPSTREAM_PORT" in
    ''|*[!0-9]*) echo "egress-proxy: invalid UPSTREAM_PORT" >&2; exit 1 ;;
esac
if [ "$UPSTREAM_PORT" -lt 1 ] || [ "$UPSTREAM_PORT" -gt 65535 ]; then
    echo "egress-proxy: UPSTREAM_PORT out of range" >&2
    exit 1
fi

# Require the operator's approved tuple to match the actual TLS destination.
case "${AI_REGION:-}" in ''|*[!a-z0-9_]*) echo "Invalid AI_REGION" >&2; exit 1 ;; esac
case "${AI_REGIONAL_DEPLOYMENT:-}" in ''|*[!a-zA-Z0-9_.-]*) echo "Invalid deployment" >&2; exit 1 ;; esac
case "${AI_REGIONAL_MODEL:-}" in ''|*[!a-zA-Z0-9_./:+-]*) echo "Invalid model" >&2; exit 1 ;; esac
case "$UPSTREAM_HOST" in *[!a-z0-9.-]*) echo "Invalid upstream" >&2; exit 1 ;; esac
route="$AI_REGION|$AI_REGIONAL_DEPLOYMENT|https://$UPSTREAM_HOST:$UPSTREAM_PORT/v1/chat/completions|$AI_REGIONAL_MODEL"
if [ "$UPSTREAM_PORT" != 443 ] || [ "$route" != "${AI_REGIONAL_APPROVAL:-}" ]; then
    echo "egress-proxy: regional destination does not match approval" >&2
    exit 1
fi

case "$LISTEN_PORT" in
    ''|*[!0-9]*) echo "egress-proxy: invalid LISTEN_PORT" >&2; exit 1 ;;
esac
if [ "$LISTEN_PORT" -lt 1024 ] || [ "$LISTEN_PORT" -gt 65535 ]; then
    echo "egress-proxy: LISTEN_PORT must be an unprivileged port (1024..65535)" >&2
    exit 1
fi

if [ -n "${PROXY_RESOLVER:-}" ]; then
    DNS_RESOLVER="$PROXY_RESOLVER"
else
    DNS_RESOLVER="$(awk '/^nameserver[ \t]+/ { print $2; exit }' /etc/resolv.conf 2>/dev/null || true)"
    if [ -z "$DNS_RESOLVER" ]; then
        DNS_RESOLVER="127.0.0.11"
    fi
fi

case "$DNS_RESOLVER" in
    *:* )
        case "$DNS_RESOLVER" in
            \[*\]) ;;
            *) DNS_RESOLVER="[$DNS_RESOLVER]" ;;
        esac
        ;;
esac

if ! printf '%s' "$DNS_RESOLVER" | grep -Eq '^(\[[0-9a-fA-F:]+\]|[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)$'; then
    echo "egress-proxy: invalid DNS resolver address" >&2
    exit 1
fi

if [ ! -r "$KEY_FILE" ]; then
    echo "egress-proxy: cannot read UPSTREAM_API_KEY_FILE ($KEY_FILE)" >&2
    exit 1
fi

umask 077
awk \
    -v route="$route" \
    -v key_file="$KEY_FILE" \
    -v upstream_host="$UPSTREAM_HOST" \
    -v upstream_port="$UPSTREAM_PORT" \
    -v listen_port="$LISTEN_PORT" \
    -v dns_resolver="$DNS_RESOLVER" '
function replace_all(str, find, repl,    out, pos, flen) {
    out = ""
    flen = length(find)
    while ((pos = index(str, find)) > 0) {
        out = out substr(str, 1, pos - 1) repl
        str = substr(str, pos + flen)
    }
    return out str
}
BEGIN {
    api_key = ""
    has_kv = 0
    raw_lines = 0
    while ((getline line < key_file) > 0) {
        gsub(/\r$/, "", line)
        gsub(/^[ \t]+|[ \t]+$/, "", line)
        if (line == "" || substr(line, 1, 1) == "#") {
            continue
        }
        if (index(line, "=") > 0) {
            has_kv = 1
            if (index(line, "AI_PROVIDER_API_KEY=") == 1) {
                if (api_key != "") {
                    print "egress-proxy: duplicate AI_PROVIDER_API_KEY entries" > "/dev/stderr"
                    exit 1
                }
                val = substr(line, length("AI_PROVIDER_API_KEY=") + 1)
                gsub(/^[ \t]+|[ \t]+$/, "", val)
                api_key = val
            }
        } else {
            raw_lines++
            if (raw_lines == 1 && !has_kv) {
                api_key = line
            }
        }
    }
    close(key_file)
    if (has_kv && raw_lines > 0) {
        print "egress-proxy: cannot mix raw key and KEY=VALUE lines" > "/dev/stderr"
        exit 1
    }
    if (!has_kv && raw_lines > 1) {
        print "egress-proxy: raw key file must contain a single key line" > "/dev/stderr"
        exit 1
    }
    if (api_key == "") {
        print "egress-proxy: AI_PROVIDER_API_KEY not found in UPSTREAM_API_KEY_FILE" > "/dev/stderr"
        exit 1
    }
    if (!has_kv && index(api_key, "=") > 0) {
        print "egress-proxy: raw key must not contain =" > "/dev/stderr"
        exit 1
    }
    if (api_key !~ /^[A-Za-z0-9._:\/+=-]+$/) {
        print "egress-proxy: provider API key contains disallowed characters" > "/dev/stderr"
        exit 1
    }
}
{
    line = $0
    line = replace_all(line, "__APPROVED_ROUTE__", route)
    line = replace_all(line, "__UPSTREAM_HOST__", upstream_host)
    line = replace_all(line, "__UPSTREAM_PORT__", upstream_port)
    line = replace_all(line, "__LISTEN_PORT__", listen_port)
    line = replace_all(line, "__DNS_RESOLVER__", dns_resolver)
    line = replace_all(line, "__UPSTREAM_API_KEY__", api_key)
    print line
}
' "$TEMPLATE" > "$OUT_CONF"

ulimit -c 0 2>/dev/null || true
nginx -t -e /dev/stderr -c "$OUT_CONF"
exec nginx -e /dev/stderr -c "$OUT_CONF" -g "daemon off;"
