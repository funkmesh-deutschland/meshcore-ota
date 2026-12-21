import os
import pty
import struct
import subprocess
import sys
import threading
import time

tools = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
fixture = sys.argv[1]
master, slave = pty.openpty()
sent, logins, commands, failures = [], [], [], 0
asked = []
hello = []
reboots = []
info = bytes([5, 1, 22, 22]) + bytes(range(32)) + bytes(12) + struct.pack("<II", 869618, 62500) + bytes([8, 8]) + b"Testcompanion"
target_key = bytes([0x77, 0x01, 0x02, 0x03]) + bytes(range(28))
other_key = bytes([0x55]) * 32
waiting = []


def frame(data):
    return b">" + struct.pack("<H", len(data)) + data


def contact(key, kind, path_len, path, name):
    return bytes([3]) + key + bytes([kind, 0, path_len]) + path.ljust(64, b"\0") + name.ljust(32, b"\0") + bytes(16)


def device():
    buf = b""
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            return
        buf += chunk
        while True:
            start = buf.find(b"<")
            if start < 0 or len(buf) < start + 3:
                break
            size = struct.unpack("<H", buf[start + 1:start + 3])[0]
            if len(buf) < start + 3 + size:
                break
            data = buf[start + 3:start + 3 + size]
            buf = buf[start + 3 + size:]
            if data[0] == 19:
                reboots.append(data[1:])
            elif data[0] == 1:
                os.write(master, frame(info))
            elif data[0] == 22:
                os.write(master, frame(bytes([13, 9, 100, 40]) + bytes(4) + b"1 Nov 2026\0\0" + b"T1000"))
            elif data[0] == 4:
                os.write(master, frame(bytes([2]) + struct.pack("<I", 3)))
                os.write(master, frame(contact(target_key, 2, 0x41, bytes.fromhex("aa01"), b"Mast North")))
                os.write(master, frame(contact(other_key, 2, 0xFF, b"", b"Mast South")))
                os.write(master, frame(contact(bytes([0x66]) * 32, 1, 0, b"", b"Phone")))
                os.write(master, frame(bytes([4]) + struct.pack("<I", 0)))
            elif data[0] == 26:
                logins.append((data[1:33], data[33:]))
                os.write(master, frame(bytes([6, 0]) + data[1:5] + struct.pack("<I", 500)))
                os.write(master, frame(bytes([0x85 if data[33:] == b"secret" else 0x86, 1]) + data[1:7]))
            elif data[0] == 2:
                text = data[13:].decode()
                commands.append((data[1], data[7:13], text))
                os.write(master, frame(bytes([6, 0, 0, 0, 0, 0]) + struct.pack("<I", 500)))
                reply = "OK fw=a1 loading v2 40/93 w=40 old=1 id=0011223344556677" if text == "ota info" else "OK 5615d82a:53:12s"
                waiting.append(bytes([7]) + data[7:13] + bytes([0xFF, 1]) + struct.pack("<I", 1) + reply.encode())
                os.write(master, frame(bytes([0x83])))
            elif data[0] == 42:
                if data[2:34] == target_key:
                    os.write(master, frame(bytes([22]) + struct.pack("<I", 1) + bytes([0x42]) + bytes.fromhex("bb02aa01")))
                else:
                    os.write(master, frame(bytes([1, 2])))
            elif data[0] == 10:
                os.write(master, frame(waiting.pop(0) if waiting else bytes([10])))
            elif data[0] == 25:
                hops = data[1] & 63
                width = (data[1] >> 6) + 1
                payload = data[2 + hops * width:]
                sent.append((data[1], data[2:2 + hops * width], payload))
                os.write(master, frame(bytes([0])))
                if payload[:3] == b"L2\x07" and hello:
                    os.write(master, frame(bytes([0x84, 40, 0xC4, 0xFF]) + hello[0]))
                if payload[:3] == b"L2\x01" and not asked:
                    asked.append(1)
                    body = payload[4:]
                    request = b"L2\x02\x00" + body[0:4] + b"\x77\x01\x02\x03" + body[4:12] + bytes([0]) + struct.pack("<I", 0xFFFFFFFF)
                    os.write(master, frame(bytes([0x84, 40, 0xC4, 0xFF]) + request))


def check(ok, text):
    global failures
    if not ok:
        failures += 1
        print("ERROR:", text)


def run(args, until=None, limit=300.0):
    proc = subprocess.Popen([sys.executable, os.path.join(tools, "mcota.py")] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if until:
        deadline = time.monotonic() + limit
        while not until() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.2)
        time.sleep(6.0)
        proc.terminate()
    return proc.communicate()[0]


def mcota_kinds(routed=None):
    return [p[2] for _, path, p in list(sent) if p[:2] == b"L2" and (routed is None or bool(path) == routed)]



threading.Thread(target=device, daemon=True).start()
port = os.ttyname(slave)
import hashlib, shutil, socket, tempfile, json, base64, urllib.request, urllib.error
sys.path.insert(0, tools)
import mcota
work = tempfile.mkdtemp(prefix="mcota-web-")
run(["--dir", work, "init"])
os.makedirs(os.path.join(work, "firmware"), exist_ok=True)
os.makedirs(os.path.join(work, "install"), exist_ok=True)
open(os.path.join(work, "install", "Xiao_nrf52_repeater-v1.18.0+1-mcota.zip"), "wb").write(b"zipdata")
shutil.copy(os.path.join(fixture, "old.bin"), os.path.join(work, "firmware", "sim_board-v1.0.0+1-test.bin"))
probe = socket.socket()
probe.bind(("127.0.0.1", 0))
WEB = probe.getsockname()[1]
probe.close()
base = f"http://127.0.0.1:{WEB}"
def get(path):
    return json.load(urllib.request.urlopen(base + path, timeout=10))
def post(name, body):
    req = urllib.request.Request(base + "/api/" + name, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        return 200, json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)
proc = subprocess.Popen([sys.executable, os.path.join(tools, "mcota.py"), "--dir", work, "web", "--web", str(WEB), "--offline"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    time.sleep(3)
    st = get("/api/state")
    check(st["link"]["problem"] and not st["link"]["running"], f"no problem shown without companion: {st.get('link')}")
    su = get("/api/setup")
    check(su["key"]["id"] and su["config"]["serial"] == "", "setup without companion wrong")
    code, r = post("cli", {"id": "77010203", "password": "x", "commands": "ota info"})
    check(code == 400 and "not connected" in r["error"], f"cli without companion: {code} {r}")
    code, r = post("link", {"kind": "serial", "port": port, "airtime": "5", "airtime_max": "5", "hops": 2, "test": True})
    check(code == 200, f"link save failed {r}")
    for _ in range(40):
        st = get("/api/state")
        if st["companion"]: break
        time.sleep(0.5)
    check(st["companion"] and st["companion"]["name"] == "Testcompanion" and st["link"]["running"], f"companion not connected via web: {st['link']}")
    su = get("/api/setup")
    check({c["name"] for c in su["contacts"]} == {"Mast North", "Mast South"}, f"contacts: {su['contacts']}")
    code, r = post("add_contacts", {"ids": ["77010203"]})
    check(code == 200 and "77010203" in json.load(open(os.path.join(work, "repeaters.json"))), "add contact failed")
    code, r = post("presets", {"presets": [{"name": "standard", "values": {"tx": "20", "advert.interval": "120"}}]})
    check(code == 200, f"presets save failed {r}")
    code, r = post("presets", {"presets": [{"name": "bad", "values": {"password": "x"}}]})
    check(code == 400, f"bad preset accepted {r}")
    su = get("/api/setup")
    check(su["settings"]["presets"][0]["values"]["tx"] == "20" and su["settings"]["revision"] >= 1, f"preset not stored {su['settings']}")
    code, r = post("send_settings", {})
    check(code == 200, f"send settings {r}")
    code, r = post("cli", {"id": "77010203", "password": "secret", "commands": "ota info\nota peers"})
    check(code == 200 and r["replies"][0]["reply"].startswith("OK fw=a1") and len(r["replies"]) == 2, f"cli failed {code} {r}")
    code, r = post("cli", {"id": "77010203", "password": "wrong", "commands": "ota info"})
    check(code == 400 and "Login" in r["error"], f"wrong password not reported {code} {r}")
    code, r = post("route", {"id": "55555555", "hops": "aa,bb"})
    check(code == 200, f"route failed {r}")
    code, r = post("route", {"id": "55555555", "hops": "zz"})
    check(code == 400, f"bad route accepted {r}")
    code, r = post("discover", {"id": "55555555"})
    check(code == 200, f"discover failed {r}")
    code, r = post("ask_all", {})
    check(code == 200, "ask all")
    time.sleep(4)
    code, r = post("query", {"id": "55555555"})
    check(code == 200, "ask now")
    time.sleep(4)
    st = get("/api/state")
    texts = [e["text"] for e in st["log"]]
    check(any("Asking Mast South via aa > bb" in t for t in texts), f"ask now not logged with its route: {texts[:8]}")
    code, r = post("reboot", {})
    for _ in range(120):
        texts = [e["text"] for e in get("/api/state")["log"]]
        if reboots and any("restarting" in t for t in texts): break
        time.sleep(0.5)
    check(code == 200 and reboots == [b"reboot"] and any("restarting" in t for t in texts), f"companion restart not sent: {code} {reboots} {texts[:4]}")
    for _ in range(20):
        if not get("/api/state")["link"]["running"]: break
        time.sleep(0.5)
    for _ in range(120):
        st = get("/api/state")
        if st["companion"] and st["link"]["running"]: break
        time.sleep(0.5)
    stored = json.load(open(os.path.join(work, "repeaters.json"))).get("55555555", {}).get("route")
    check(stored == "aa,bb", f"manual route not stored: {stored}")
    check(any(t == bytes.fromhex("55555555") and p == bytes.fromhex("aabb") for t, p, _ in mcota.stored_routes(work, [])), "stored route not used at the start")
    check(any("Route to Mast South: via aa > bb (by hand)" in t for t in texts), f"manual route not logged: {texts[:8]}")
    check(any("Path discovery" in t or "Discovering" in t for t in texts), f"discover not logged: {texts[:8]}")
    body = urllib.request.urlopen(base + "/files/install/Xiao_nrf52_repeater-v1.18.0+1-mcota.zip", timeout=5).read()
    check(body == b"zipdata", "download failed")
    for bad in ("/files/keys/signing.key", "/files/install/../keys/signing.key", "/files/install/%2e%2e%2fkeys%2fsigning.key"):
        try:
            urllib.request.urlopen(base + bad, timeout=5); check(False, f"{bad} served")
        except urllib.error.HTTPError as e:
            check(e.code == 404, f"{bad} gave {e.code}")
    pub = urllib.request.urlopen(base + "/files/public.txt", timeout=5).read()
    check(b"Key ID" in pub or len(pub) > 20, "public.txt")
    code, r = post("custom", {"device": "Xiao_nrf52_repeater", "flags": "-DFOO=1"})
    check(code == 200 and get("/api/setup")["custom"]["flags"].get("Xiao_nrf52_repeater") == "-DFOO=1", f"custom flags {r}")
    code, r = post("custom", {"device": "Xiao_nrf52_repeater", "flags": ""})
    code, r = post("web_config", {"port": 9999, "wide": True, "password": "pw"})
    cfg = json.load(open(os.path.join(work, "config.json")))
    check(code == 200 and cfg["web"] == 9999 and cfg["listen"] == "0.0.0.0" and cfg["web_password"] == "pw", f"web config {cfg}")
    old_id = get("/api/setup")["key"]["id"]
    newkey = os.urandom(32).hex().encode()
    code, r = post("key_import", {"data": base64.b64encode(newkey).decode()})
    check(code == 200 and get("/api/setup")["key"]["id"] != old_id, f"key import {code} {r}")
    for _ in range(40):
        st = get("/api/state")
        if st["companion"] and st["link"]["running"]: break
        time.sleep(0.5)
    check(st["link"]["running"], "no reconnect after key import")
    page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
    check("tabSetup" in page, "page lacks setup")
finally:
    proc.terminate()
    out = proc.communicate(timeout=20)[0]
if failures:
    print(out[-1500:])
shutil.rmtree(work, ignore_errors=True)
print("Web setup:", failures, "errors")
sys.exit(1 if failures else 0)
