"""Run talos/scripts/onvif-set-bitrate.sh against a stdlib mock ONVIF media service.

The mock checks the WS-Security digest, maps a profile to its encoder token and
records the SetVideoEncoderConfiguration body, so the tests can assert that only
RateControl/BitrateLimit changes and that HTTP and SOAP faults fail the script.
"""

import base64
import copy
import hashlib
import shutil
import subprocess
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "talos" / "scripts" / "onvif-set-bitrate.sh"

S = "http://www.w3.org/2003/05/soap-envelope"
TRT = "http://www.onvif.org/ver10/media/wsdl"
TT = "http://www.onvif.org/ver10/schema"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
VENDOR = "urn:example:vendor"

USER, PASS = "admin", "pass word"
PROFILE, ENC_TOKEN = "PROFILE_B", "VEC_B"

CONFIG = f"""<trt:Configuration xmlns:trt="{TRT}" xmlns:tt="{TT}" xmlns:v="{VENDOR}" token="{ENC_TOKEN}">
<tt:Name>sub</tt:Name><tt:UseCount>1</tt:UseCount><tt:Encoding>H264</tt:Encoding>
<tt:Resolution><tt:Width>640</tt:Width><tt:Height>360</tt:Height></tt:Resolution>
<tt:Quality>3</tt:Quality>
<tt:RateControl><tt:FrameRateLimit>12</tt:FrameRateLimit><tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>512</tt:BitrateLimit></tt:RateControl>
<tt:H264><tt:GovLength>24</tt:GovLength><tt:H264Profile>Main</tt:H264Profile></tt:H264>
<tt:SessionTimeout>PT60S</tt:SessionTimeout>
<v:Extension><v:SmartCodec>on</v:SmartCodec></v:Extension>
</trt:Configuration>"""

pytestmark = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("bash", "curl", "openssl")),
    reason="needs bash, curl and openssl",
)


def envelope(body):
    return f'<?xml version="1.0"?><s:Envelope xmlns:s="{S}" xmlns:trt="{TRT}" xmlns:tt="{TT}"><s:Body>{body}</s:Body></s:Envelope>'


FAULT = envelope("<s:Fault><s:Code><s:Value>s:Sender</s:Value></s:Code><s:Reason><s:Text>nope</s:Text></s:Reason></s:Fault>")


class Camera:
    """State shared by the handler: the stored config and how to misbehave."""

    def __init__(self, fail_set=None, clamp=None):
        self.config = ET.fromstring(CONFIG)
        self.fail_set = fail_set  # None, "http500" or "fault200"
        self.clamp = clamp
        self.set_bodies = []

    def auth_ok(self, root):
        token = root.find(f".//{{{WSSE}}}UsernameToken")
        if token is None:
            return False
        nonce = base64.b64decode(token.findtext(f"{{{WSSE}}}Nonce"))
        created = token.findtext(f"{{{WSU}}}Created").encode()
        want = base64.b64encode(hashlib.sha1(nonce + created + PASS.encode()).digest()).decode()
        return token.findtext(f"{{{WSSE}}}Username") == USER and token.findtext(f"{{{WSSE}}}Password") == want

    def handle(self, raw):
        root = ET.fromstring(raw)
        if not self.auth_ok(root):
            return 400, FAULT
        op = root.find(f"{{{S}}}Body")[0]
        name = op.tag.split("}")[1]
        if name == "GetProfile":
            if op.findtext(f"{{{TRT}}}ProfileToken") != PROFILE:
                return 400, FAULT
            return 200, envelope(
                f'<trt:GetProfileResponse><trt:Profile token="{PROFILE}"><tt:Name>b</tt:Name>'
                f'<tt:VideoEncoderConfiguration token="{ENC_TOKEN}"><tt:Name>sub</tt:Name></tt:VideoEncoderConfiguration>'
                "</trt:Profile></trt:GetProfileResponse>"
            )
        if name == "GetVideoEncoderConfiguration":
            if op.findtext(f"{{{TRT}}}ConfigurationToken") != ENC_TOKEN:
                return 400, FAULT
            body = ET.tostring(self.config, encoding="unicode")
            return 200, envelope(f"<trt:GetVideoEncoderConfigurationResponse>{body}</trt:GetVideoEncoderConfigurationResponse>")
        if name == "SetVideoEncoderConfiguration":
            self.set_bodies.append(op)
            # Apply before any failure, so the read-back passes and only the fault check can fail the run.
            self.config = copy.deepcopy(op.find(f"{{{TRT}}}Configuration"))
            if self.clamp is not None:
                self.config.find(f"{{{TT}}}RateControl/{{{TT}}}BitrateLimit").text = str(self.clamp)
            if self.fail_set == "http500":
                return 500, FAULT
            if self.fail_set == "fault200":
                return 200, FAULT
            return 200, envelope("<trt:SetVideoEncoderConfigurationResponse/>")
        return 400, FAULT


def run(camera, bitrate, profile=PROFILE):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            code, body = camera.handle(raw)
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/soap+xml")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return subprocess.run(
            ["bash", str(SCRIPT), "127.0.0.1", str(server.server_port), USER, PASS, profile, bitrate],
            capture_output=True, text=True, timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()


def canonical(elem):
    return ET.canonicalize(ET.tostring(elem, encoding="unicode"), strip_text=True)


def test_changes_only_bitrate_limit():
    camera = Camera()
    done = run(camera, "004096")
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(camera.set_bodies) == 1
    op = camera.set_bodies[0]
    assert op.findtext(f"{{{TRT}}}ForcePersistence") == "true"
    sent = op.find(f"{{{TRT}}}Configuration")
    expected = ET.fromstring(CONFIG)
    expected.find(f"{{{TT}}}RateControl/{{{TT}}}BitrateLimit").text = "4096"
    assert canonical(sent) == canonical(expected)


@pytest.mark.parametrize("fail_set,message", [("http500", "request failed"), ("fault200", "SOAP fault")])
def test_set_fault_fails(fail_set, message):
    done = run(Camera(fail_set=fail_set), "4096")
    assert done.returncode != 0, done.stdout
    assert message in done.stderr
    assert "Done." not in done.stdout


def test_unknown_profile_fails():
    camera = Camera()
    done = run(camera, "4096", profile="PROFILE_X")
    assert done.returncode != 0, done.stdout
    assert camera.set_bodies == []


def test_clamped_value_fails_verification():
    done = run(Camera(clamp=2048), "4096")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "verification failed" in done.stderr


@pytest.mark.parametrize("bitrate", ["0", "000", "abc", "-5", "100001", "99999999999999999999"])
def test_bad_bitrate_rejected_before_any_request(bitrate):
    camera = Camera()
    done = run(camera, bitrate)
    assert done.returncode == 2, done.stdout + done.stderr
    assert camera.set_bodies == []
