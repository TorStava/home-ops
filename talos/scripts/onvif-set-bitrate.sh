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

# Serialize token text before inserting the request into the SOAP envelope.
get_request() {
    python3 -I - "$@" <<'PY'
import sys
import xml.etree.ElementTree as ET

operation, field, token = sys.argv[1:]
request = ET.Element("trt:" + operation)
ET.SubElement(request, "trt:" + field).text = token
print(ET.tostring(request, encoding="unicode"))
PY
}

soap() {
    local resp
    resp=$(curl -sS --fail-with-body --connect-timeout 5 --max-time 20 \
        -H "Content-Type: application/soap+xml; charset=utf-8" \
        -d "$(envelope "$1")" "$ENDPOINT") || { echo "request failed: $resp" >&2; return 1; }
    printf '%s' "$resp"
}

# Both encoder reads must select the same configuration and bitrate field.
media_response() {
    python3 -I -c '
import re
import sys
from xml.dom import XMLNS_NAMESPACE, minidom
from xml.parsers.expat import ExpatError

SOAP = "http://www.w3.org/2003/05/soap-envelope"
TRT = "http://www.onvif.org/ver10/media/wsdl"
TT = "http://www.onvif.org/ver10/schema"

def child(parent, namespace, name):
    matches = [n for n in parent.childNodes if n.namespaceURI == namespace and n.localName == name]
    if len(matches) != 1:
        sys.exit(f"expected one {name} under {parent.nodeName}")
    return matches[0]

def check_token(node, expected):
    if node.getAttribute("token") != expected:
        sys.exit(f"unexpected {node.localName} token")

try:
    doc = minidom.parse(sys.stdin.buffer)
except ExpatError as error:
    sys.exit(f"invalid SOAP response: {error}")

body = child(child(doc, SOAP, "Envelope"), SOAP, "Body")
if any(n.namespaceURI == SOAP and n.localName == "Fault" for n in body.childNodes):
    sys.exit("SOAP fault")

action = sys.argv[1]
if action == "profile":
    profile = child(child(body, TRT, "GetProfileResponse"), TRT, "Profile")
    check_token(profile, sys.argv[2])
    encoder = child(profile, TT, "VideoEncoderConfiguration").getAttribute("token")
    if not encoder.strip():
        sys.exit("missing video encoder token")
    print(encoder)
    sys.exit()
if action == "set":
    child(body, TRT, "SetVideoEncoderConfigurationResponse")
    sys.exit()

token, bitrate = sys.argv[2:]
cfg = child(child(body, TRT, "GetVideoEncoderConfigurationResponse"), TRT, "Configuration")
check_token(cfg, token)
limit = child(child(cfg, TT, "RateControl"), TT, "BitrateLimit")
if any(n.nodeType == n.ELEMENT_NODE for n in limit.childNodes):
    sys.exit("invalid BitrateLimit")
value = "".join(n.data for n in limit.childNodes if n.nodeType in (n.TEXT_NODE, n.CDATA_SECTION_NODE)).strip()
if not re.fullmatch(r"[+-]?[0-9]+", value):
    sys.exit("invalid BitrateLimit")
if action == "verify":
    if int(value) != int(bitrate):
        sys.exit(f"verification failed: BitrateLimit is {value}")
    sys.exit()

print("current BitrateLimit: " + value, file=sys.stderr)
while limit.firstChild:
    limit.removeChild(limit.firstChild)
limit.appendChild(doc.createTextNode(bitrate))

# Keep original prefixes, including those in QName values such as xsi:type.
# Copy inherited declarations nearest first so local bindings take precedence.
parent = cfg.parentNode
while parent.nodeType == parent.ELEMENT_NODE:
    for attr in parent.attributes.values():
        if attr.namespaceURI == XMLNS_NAMESPACE and not cfg.hasAttribute(attr.name):
            cfg.setAttributeNS(XMLNS_NAMESPACE, attr.name, attr.value)
    parent = parent.parentNode
print("<trt:SetVideoEncoderConfiguration>" + cfg.toxml()
      + "<trt:ForcePersistence>true</trt:ForcePersistence></trt:SetVideoEncoderConfiguration>")
' "$@"
}

echo "=== Step 1: Resolving profile ${PROFILE} on ${HOST}:${PORT} ==="
GET_PROFILE=$(get_request GetProfile ProfileToken "$PROFILE")
ENC_TOKEN=$(soap "$GET_PROFILE" | media_response profile "$PROFILE")
echo "Encoder configuration token: ${ENC_TOKEN}"

echo "=== Step 2: Fetching current encoder configuration ==="
GET_CONFIG=$(get_request GetVideoEncoderConfiguration ConfigurationToken "$ENC_TOKEN")
SET_BODY=$(soap "$GET_CONFIG" | media_response update "$ENC_TOKEN" "$BITRATE")

echo "=== Step 3: Setting BitrateLimit to ${BITRATE} kbps ==="
soap "$SET_BODY" | media_response set

echo "=== Step 4: Verifying ==="
soap "$GET_CONFIG" | media_response verify "$ENC_TOKEN" "$BITRATE"
echo "Done. BitrateLimit on ${ENC_TOKEN} (profile ${PROFILE}) is now ${BITRATE} kbps."
