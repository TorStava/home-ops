#!/usr/bin/env bash
set -euo pipefail

# Usage: ./onvif-set-bitrate.sh <host> <port> <username> <password> <profile_token> <bitrate_kbps>
# Example: ./onvif-set-bitrate.sh 192.0.2.10 10080 admin password PROFILE_000 4096
#
# Resolves <profile_token> to its video encoder configuration, fetches that
# configuration and changes only RateControl/BitrateLimit; every other setting
# is sent back unchanged. <bitrate_kbps> is 1-100000. Tests: scripts/tests/test_onvif_set_bitrate.py.

HOST="${1:?Usage: $0 <host> <port> <user> <pass> <profile_token> <bitrate>}"
PORT="${2:?}"
USER="${3:?}"
PASS="${4:?}"
PROFILE="${5:?}"
BITRATE="${6:?}"

# 1-100000 kbps. Strip leading zeros and check the length before any arithmetic,
# so a long digit string cannot overflow 64-bit $(( )) and pass the range check.
bad_bitrate() { echo "bitrate must be an integer from 1 to 100000 (kbps)" >&2; exit 2; }
case "$BITRATE" in
    '' | *[!0-9]*) bad_bitrate ;;
esac
BITRATE="${BITRATE#"${BITRATE%%[!0]*}"}"
[ -n "$BITRATE" ] && [ "${#BITRATE}" -le 6 ] && [ "$BITRATE" -le 100000 ] || bad_bitrate

ENDPOINT="http://${HOST}:${PORT}/onvif/media_service"

gen_ws_security() {
    local nonce_raw
    nonce_raw=$(openssl rand 16)
    local nonce_b64
    nonce_b64=$(echo -n "$nonce_raw" | base64)
    local created
    created=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
    local digest
    digest=$(printf '%s%s%s' "$nonce_raw" "$created" "$PASS" | openssl dgst -sha1 -binary | base64)

    cat <<HEADER
      <Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
        <UsernameToken>
          <Username>${USER}</Username>
          <Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">${digest}</Password>
          <Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">${nonce_b64}</Nonce>
          <Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">${created}</Created>
        </UsernameToken>
      </Security>
HEADER
}

# envelope <body-xml>: wrap a body in a SOAP envelope with fresh WS-Security.
envelope() {
    cat <<SOAP
<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:trt="http://www.onvif.org/ver10/media/wsdl"
            xmlns:tt="http://www.onvif.org/ver10/schema">
  <s:Header>
$(gen_ws_security)
  </s:Header>
  <s:Body>
$1
  </s:Body>
</s:Envelope>
SOAP
}

# soap <body-xml>: send a request, print the response, fail on transport errors or SOAP faults.
soap() {
    local resp
    resp=$(curl -sS --fail-with-body --connect-timeout 5 --max-time 20 \
        -H "Content-Type: application/soap+xml; charset=utf-8" \
        -d "$(envelope "$1")" "$ENDPOINT") || { echo "request failed: $resp" >&2; return 1; }
    printf '%s' "$resp" | python3 -I -c '
import sys
import xml.etree.ElementTree as ET
root = ET.fromstring(sys.stdin.read())
if any(e.tag.endswith("}Fault") for e in root.iter()):
    sys.exit("SOAP fault: " + " ".join(t.strip() for t in root.itertext() if t.strip()))
' >&2 || return 1
    printf '%s' "$resp"
}

echo "=== Step 1: Resolving profile ${PROFILE} on ${HOST}:${PORT} ==="
PROFILE_XML=$(soap "<trt:GetProfile><trt:ProfileToken>${PROFILE}</trt:ProfileToken></trt:GetProfile>")
ENC_TOKEN=$(printf '%s' "$PROFILE_XML" | python3 -I -c '
import sys
import xml.etree.ElementTree as ET
for e in ET.fromstring(sys.stdin.read()).iter():
    if e.tag.endswith("}VideoEncoderConfiguration") and e.get("token"):
        print(e.get("token")); break
')
[ -n "$ENC_TOKEN" ] || { echo "profile ${PROFILE} has no video encoder configuration" >&2; exit 1; }
echo "Encoder configuration token: ${ENC_TOKEN}"

echo "=== Step 2: Fetching current encoder configuration ==="
CURRENT=$(soap "<trt:GetVideoEncoderConfiguration><trt:ConfigurationToken>${ENC_TOKEN}</trt:ConfigurationToken></trt:GetVideoEncoderConfiguration>")

# Rewrite only BitrateLimit; print the Set request body with everything else as returned.
SET_BODY=$(printf '%s' "$CURRENT" | python3 -I -c '
import sys
import xml.etree.ElementTree as ET
TRT = "http://www.onvif.org/ver10/media/wsdl"
TT = "http://www.onvif.org/ver10/schema"
ET.register_namespace("trt", TRT)
ET.register_namespace("tt", TT)
cfg = next((e for e in ET.fromstring(sys.stdin.read()).iter() if e.tag.endswith("}Configuration")), None)
if cfg is None:
    sys.exit("no Configuration in response")
limit = cfg.find("{%s}RateControl/{%s}BitrateLimit" % (TT, TT))
if limit is None:
    sys.exit("configuration has no RateControl/BitrateLimit")
print("current BitrateLimit: " + limit.text, file=sys.stderr)
limit.text = sys.argv[1]
cfg.tag = "{%s}Configuration" % TRT
print("<trt:SetVideoEncoderConfiguration>" + ET.tostring(cfg, encoding="unicode")
      + "<trt:ForcePersistence>true</trt:ForcePersistence></trt:SetVideoEncoderConfiguration>")
' "$BITRATE")

echo "=== Step 3: Setting BitrateLimit to ${BITRATE} kbps ==="
soap "$SET_BODY" >/dev/null

echo "=== Step 4: Verifying ==="
VERIFIED=$(soap "<trt:GetVideoEncoderConfiguration><trt:ConfigurationToken>${ENC_TOKEN}</trt:ConfigurationToken></trt:GetVideoEncoderConfiguration>" |
    python3 -I -c '
import sys
import xml.etree.ElementTree as ET
for e in ET.fromstring(sys.stdin.read()).iter():
    if e.tag.endswith("}BitrateLimit"):
        print(e.text); break
')
[ "$VERIFIED" = "$BITRATE" ] || { echo "verification failed: BitrateLimit is '${VERIFIED}'" >&2; exit 1; }

echo "Done. BitrateLimit on ${ENC_TOKEN} (profile ${PROFILE}) is now ${BITRATE} kbps; other settings untouched."
