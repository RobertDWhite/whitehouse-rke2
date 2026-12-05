"""Pull AI Port camera video from Protect's RTSPS restream (7441) instead of plain RTSP (7447).

For UniFi cameras paired with the AI Port, Protect hands Keystone its restream as
ip/port(7447)/uri. Protect serves the same stream token over TLS on 7441, so the relay
and detector read rtsps://<ip>:7441/<token> and camera video never crosses the network
in the clear. Protect's 7441 TLS is classical (X25519), not post-quantum.

Fails the image build if upstream changes the line being replaced.
"""
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
old = """payload = {**payload, "streamUrl": f"rtsp://{host}:{source['port']}/{source['uri']}"}"""
new = """payload = {**payload, "streamUrl": f"rtsps://{host}:7441/{source['uri']}"}  # keystone-aio-pq: TLS restream"""
text = path.read_text(encoding="utf-8")
if text.count(old) != 1:
    sys.exit(f"aiport_rtsps: expected exactly one restream URL line in {path}")
path.write_text(text.replace(old, new), encoding="utf-8")
print("aiport_rtsps: AI Port restream now uses rtsps://<ip>:7441")
