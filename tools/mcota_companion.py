import asyncio
import os
import struct
import time

CMD_APP_START = 1
CMD_SEND_TXT_MSG = 2
CMD_GET_CONTACTS = 4
CMD_SYNC_NEXT_MESSAGE = 10
CMD_SET_DEVICE_TIME = 6
CMD_RESET_PATH = 13
CMD_REBOOT = 19
CMD_DEVICE_QUERY = 22
CMD_SEND_RAW_DATA = 25
CMD_SEND_LOGIN = 26
CMD_GET_ADVERT_PATH = 42
CMD_PATH_DISCOVERY = 52
CMD_GET_STATS = 56
RESP_OK = 0
RESP_ERR = 1
RESP_CONTACT = 3
RESP_END_OF_CONTACTS = 4
RESP_SELF_INFO = 5
RESP_SENT = 6
RESP_CONTACT_MSG = 7
RESP_NO_MORE_MESSAGES = 10
RESP_DEVICE_INFO = 13
RESP_CONTACT_MSG_V3 = 16
RESP_ADVERT_PATH = 22
RESP_STATS = 24
SYNC_REPLIES = (7, 8, 10, 16, 17, 27)
SETTLE = 6.0
COMMAND_SENDS = 3
FORWARD_GAP = 1.5
SEND_ONCE = ("reboot", "clkreboot", "shutdown", "start ota", "erase")
PUSH_ADVERT = 0x80
PUSH_MSG_WAITING = 0x83
PUSH_RAW_DATA = 0x84
PUSH_LOGIN_SUCCESS = 0x85
PUSH_LOGIN_FAIL = 0x86
PUSH_LOG_RX = 0x88
PUSH_NEW_ADVERT = 0x8A
PUSH_PATH_DISCOVERY = 0x8D
DISCOVER_GAP = 90.0
DISCOVER_AGAIN = 3600.0
BUSY_QUERY_GAPS = 10
STATUS_GAPS = 15
ABSENT_AFTER = 600.0
SETTINGS_RELOAD = 60.0
MAX_HOPS = 2
WIDE_HOPS_VERSION = 14
TYPE_REPEATER = 2
TXT_CLI = 1
RAW_CUSTOM = 0x0F
OTA_MAGIC = b"L2"
DROP_WARN = 2
PATH_UNKNOWN = 0xFF
LOST = "The Bluetooth connection to the companion {} was lost. Often the MeshCore app on a phone took it over; close the app or switch off Bluetooth on the phone."
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


class SerialLink:
    def __init__(self, port):
        import serial
        self.port = serial.Serial(port, 115200, timeout=0)
        self.buffer = b""

    async def open(self):
        return None

    async def write(self, frame):
        self.port.write(b"<" + struct.pack("<H", len(frame)) + frame)

    async def frames(self):
        self.buffer += self.port.read(4096)
        out = []
        while True:
            start = self.buffer.find(b">")
            if start < 0:
                self.buffer = b""
                break
            self.buffer = self.buffer[start:]
            if len(self.buffer) < 3:
                break
            size = struct.unpack("<H", self.buffer[1:3])[0]
            if size > 300:
                self.buffer = self.buffer[1:]
                continue
            if len(self.buffer) < 3 + size:
                break
            out.append(self.buffer[3:3 + size])
            self.buffer = self.buffer[3 + size:]
        return out

    async def close(self):
        self.port.close()


class BleLink:
    def __init__(self, address):
        self.address = address
        self.queue = []
        self.client = None
        self.lost = False

    async def open(self):
        from bleak import BleakClient, BleakScanner
        device = await self._known()
        if device is None:
            device = await BleakScanner.find_device_by_address(self.address, timeout=12.0)
        if device is None:
            raise SystemExit(f"The companion {self.address} cannot be found over Bluetooth. Is it switched on, nearby and paired with this computer?")
        self.lost = False

        def gone(_):
            self.lost = True

        self.client = BleakClient(device, timeout=20.0, disconnected_callback=gone)
        step = "connect"
        try:
            await asyncio.wait_for(self.client.connect(), 30.0)
            step = "notify"
            await asyncio.wait_for(self.client.start_notify(NUS_TX, lambda _, data: self.queue.append(bytes(data))), 20.0)
        except (Exception, asyncio.TimeoutError) as error:
            try:
                await asyncio.wait_for(self.client.disconnect(), 5.0)
            except (Exception, asyncio.TimeoutError):
                pass
            if step == "notify":
                raise SystemExit(f"The companion {self.address} is connected over Bluetooth but does not let this computer receive its answers "
                                 f"({str(error) or type(error).__name__}). Usually the pairing no longer matches. Remove it with "
                                 f"'bluetoothctl remove {self.address}', pair again with the PIN of the companion and do not connect by hand.")
            raise SystemExit(f"The Bluetooth connection to the companion {self.address} could not be established: {str(error) or type(error).__name__}. "
                             "Is it paired with this computer, and is no other app connected to it, for example the MeshCore app on a phone?")

    async def _known(self):
        try:
            from bleak.backends.bluezdbus.manager import get_global_bluez_manager
            from bleak.backends.device import BLEDevice
            manager = await get_global_bluez_manager()
            for path, interfaces in manager._properties.items():
                props = interfaces.get("org.bluez.Device1")
                if props and str(props.get("Address", "")).upper() == self.address.upper():
                    return BLEDevice(self.address, props.get("Alias"), {"path": path, "props": props})
        except Exception:
            pass
        return None

    async def write(self, frame):
        if self.lost:
            raise SystemExit(LOST.format(self.address))
        await self.client.write_gatt_char(NUS_RX, frame, response=False)

    async def frames(self):
        if self.lost:
            raise SystemExit(LOST.format(self.address))
        out, self.queue = self.queue, []
        return out

    async def close(self):
        if self.client:
            try:
                await asyncio.wait_for(self.client.disconnect(), 5.0)
            except (Exception, asyncio.TimeoutError):
                pass


class Traced:
    def __init__(self, link, path):
        self.inner, self.path = link, path

    def note(self, way, frame):
        if way == ">" and frame[:1] == bytes([CMD_SEND_LOGIN]):
            frame = bytes(frame[:33])
        with open(self.path, "a", encoding="ascii") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} {way} {len(frame):3d} {bytes(frame).hex()}\n")

    async def open(self):
        return await self.inner.open()

    async def write(self, frame):
        self.note(">", frame)
        await self.inner.write(frame)

    async def frames(self):
        out = await self.inner.frames()
        for frame in out:
            self.note("<", frame)
        return out

    async def close(self):
        return await self.inner.close()


class Companion:
    def __init__(self, link):
        trace = os.environ.get("MCOTA_TRACE")
        if trace and not isinstance(link, Traced):
            link = Traced(link, trace)
        self.link = link
        self.pending = []
        self.public_key = b""
        self.name = ""
        self.sf, self.bw, self.cr, self.freq, self.tx_power = 8, 62500, 5, 0, 0
        self.firmware = "unknown"
        self.version = 0
        self.names = {}
        self.finder = None
        self.states = {}
        self.heard = []
        self.paths = []
        self.last_error = ""
        self.lat = self.lon = None
        self.air = []
        self.positions = {}
        self.keys = {}
        self.types = {}
        self.contact_list = []
        self.budget = None
        self.watcher = None
        self.settings = None
        self.actions = []
        self.absent = {}
        self.ota_heard = 0
        self.ota_passed = 0
        self.recent = {}
        self.own = {}
        self.quiet_until = 0.0
        self.hold = 0.0
        self.note = ""

    async def _wait(self, codes, timeout):
        deadline = time.monotonic() + timeout
        while True:
            self.pending += await self.link.frames()
            for i, frame in enumerate(self.pending):
                if frame and frame[0] in codes:
                    return self.pending.pop(i)
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.02)

    async def start(self):
        await self.link.open()
        await self.link.write(bytes([CMD_APP_START, 3]) + b" " * 6 + b"mcota")
        info = await self._wait((RESP_SELF_INFO,), 5.0)
        if info is None or len(info) < 58:
            raise SystemExit("The companion does not answer. Is the port right, and does it run companion firmware?")
        self.tx_power = info[2]
        self.public_key = info[4:36]
        lat, lon = struct.unpack("<ii", info[36:44])
        if lat or lon:
            self.lat, self.lon = lat / 1e6, lon / 1e6
        self.freq, self.bw = struct.unpack("<II", info[48:56])
        self.sf, self.cr = info[56], info[57]
        self.name = info[58:].decode(errors="replace")
        await self.link.write(bytes([CMD_SET_DEVICE_TIME]) + struct.pack("<I", int(time.time())))
        await self._wait((RESP_OK, RESP_ERR), 3.0)
        await self.link.write(bytes([CMD_DEVICE_QUERY, 3]))
        device = await self._wait((RESP_DEVICE_INFO, RESP_ERR), 3.0)
        if device is not None and device[0] == RESP_DEVICE_INFO and len(device) >= 20:
            self.firmware = f"version {device[1]}, {device[8:20].split(bytes([0]))[0].decode(errors='replace')}"
            self.version = device[1]

    async def send_raw(self, payload, path=b"", hop_size=1):
        from mcota_provider import lora_airtime_ms
        hops = len(path) // hop_size
        head = ((hop_size - 1) << 6) | hops if hops else 0
        self.pending = [f for f in self.pending if not f or f[0] not in (RESP_OK, RESP_ERR)]
        self.own[bytes(payload)] = time.monotonic()
        await self.link.write(bytes([CMD_SEND_RAW_DATA, head]) + path + payload)
        size = 2 + len(path) + len(payload)
        self.hold = time.monotonic() + lora_airtime_ms(size, self.sf, self.bw, self.cr) / 1000.0 * (hops + 1) + (FORWARD_GAP if hops else 0.2)
        reply = await self._wait((RESP_OK, RESP_ERR), 8.0)
        if reply is None:
            self.last_error = "no confirmation within 8 s, the packet was probably sent anyway"
            return False
        if reply[0] != RESP_OK:
            names = {1: "command not supported", 2: "not found", 3: "send buffer full", 4: "wrong state", 6: "invalid argument"}
            code = reply[1] if len(reply) > 1 else 0
            self.last_error = f"error {code} ({names.get(code, 'unknown')})"
            return False
        return True

    async def contacts(self):
        await self.link.write(bytes([CMD_GET_CONTACTS]))
        found = []
        while True:
            frame = await self._wait((RESP_CONTACT, RESP_END_OF_CONTACTS, RESP_ERR), 5.0)
            if frame is None or frame[0] != RESP_CONTACT:
                break
            if len(frame) < 132:
                continue
            path_len = frame[35]
            hop_size, hops = (path_len >> 6) + 1, path_len & 63
            lat, lon = struct.unpack("<ii", frame[136:144]) if len(frame) >= 144 else (0, 0)
            found.append({
                "key": frame[1:33], "type": frame[33], "name": frame[100:132].split(b"\0")[0].decode(errors="replace"),
                "known": path_len != PATH_UNKNOWN, "hop_size": hop_size if path_len != PATH_UNKNOWN else 0,
                "path": frame[36:36 + hop_size * hops] if path_len != PATH_UNKNOWN else b"",
                "lat": lat / 1e6 if lat or lon else None, "lon": lon / 1e6 if lat or lon else None,
            })
        return found

    async def login(self, key, password, timeout=None):
        self.pending = [f for f in self.pending if not f or f[0] not in (RESP_SENT, RESP_ERR, PUSH_LOGIN_SUCCESS, PUSH_LOGIN_FAIL)]
        await self.link.write(bytes([CMD_SEND_LOGIN]) + key + password.encode())
        sent = await self._wait((RESP_SENT, RESP_ERR), 3.0)
        if sent is None or sent[0] != RESP_SENT:
            return False
        self.login_flood = sent[1] == 1
        wait = timeout or max(30.0, struct.unpack("<I", sent[6:10])[0] / 1000.0 * 4 + 10.0)
        reply = await self._wait((PUSH_LOGIN_SUCCESS, PUSH_LOGIN_FAIL), wait)
        if reply is None or reply[0] != PUSH_LOGIN_SUCCESS:
            return False
        self.quiet_until = time.monotonic() + SETTLE
        return True

    async def stats(self):
        if not isinstance(self.link, Traced):
            return
        for kind in (0, 2):
            await self.link.write(bytes([CMD_GET_STATS, kind]))
            await self._wait((RESP_STATS, RESP_ERR), 1.0)

    async def next_message(self, key):
        await self.link.write(bytes([CMD_SYNC_NEXT_MESSAGE]))
        frame = await self._wait(SYNC_REPLIES, 3.0)
        if frame is None or frame[0] == RESP_NO_MORE_MESSAGES:
            return None, False
        body = frame[4:] if frame[0] == RESP_CONTACT_MSG_V3 else frame[1:] if frame[0] == RESP_CONTACT_MSG else b""
        if len(body) >= 12 and body[:6] == key[:6] and body[7] == TXT_CLI:
            return body[12:].decode(errors="replace"), True
        return None, True

    async def command(self, key, text, timeout=None, tell=None):
        self.note = ""
        while True:
            _, more = await self.next_message(key)
            if not more:
                if time.monotonic() >= self.quiet_until:
                    break
                await self._wait((PUSH_MSG_WAITING,), min(1.0, max(0.05, self.quiet_until - time.monotonic())))
        sends = 1 if text.strip().lower().startswith(SEND_ONCE) else COMMAND_SENDS
        how = ""
        for attempt in range(sends):
            if attempt and attempt == sends - 1 and how == "direct":
                await self.link.write(bytes([CMD_RESET_PATH]) + key)
                await self._wait((RESP_OK, RESP_ERR), 3.0)
            await self.stats()
            self.pending = [f for f in self.pending if not f or f[0] not in (RESP_SENT, RESP_ERR)]
            await self.link.write(bytes([CMD_SEND_TXT_MSG, TXT_CLI, 0]) + struct.pack("<I", int(time.time())) + key[:6] + text.encode())
            sent = await self._wait((RESP_SENT, RESP_ERR), 3.0)
            if sent is None or sent[0] != RESP_SENT:
                self.note = "the companion did not take the command" + (f" (error {sent[1]})" if sent is not None and len(sent) > 1 else "")
                return None
            how = "by flood" if sent[1] == 1 else "direct"
            if tell:
                tell(f"send {attempt + 1} of {sends}, {how}")
            deadline = time.monotonic() + (timeout or max(15.0, struct.unpack("<I", sent[6:10])[0] / 1000.0 * 2.5))
            while time.monotonic() < deadline:
                reply, more = await self.next_message(key)
                if reply is not None:
                    self.quiet_until = time.monotonic() + SETTLE / 2
                    return reply
                if not more:
                    await self._wait((PUSH_MSG_WAITING,), 2.0)
            await self.stats()
        self.quiet_until = time.monotonic() + SETTLE / 2
        self.note = f"no reply after {sends} send{'s' if sends > 1 else ''}, last one {how}"
        return None

    async def advert_path(self, key):
        self.pending = [f for f in self.pending if not f or f[0] != RESP_ADVERT_PATH]
        await self.link.write(bytes([CMD_GET_ADVERT_PATH, 0]) + bytes(key[:32]))
        frame = await self._wait((RESP_ADVERT_PATH, RESP_ERR), 3.0)
        if frame is None or frame[0] != RESP_ADVERT_PATH or len(frame) < 6:
            return None
        path_len = frame[5]
        hop_size, hops = (path_len >> 6) + 1, path_len & 63
        if len(frame) < 6 + hop_size * hops:
            return None
        inbound = [frame[6 + i * hop_size:6 + (i + 1) * hop_size] for i in range(hops)]
        return b"".join(reversed(inbound)), hop_size

    async def discover(self, key):
        self.pending = [f for f in self.pending if not f or f[0] not in (RESP_SENT, RESP_ERR)]
        await self.link.write(bytes([CMD_PATH_DISCOVERY, 0]) + bytes(key[:32]))
        reply = await self._wait((RESP_SENT, RESP_ERR), 3.0)
        if reply is None:
            self.last_error = "no answer within 3 s"
        elif reply[0] == RESP_ERR:
            self.last_error = f"error {reply[1] if len(reply) > 1 else 0}"
        return reply is not None and reply[0] == RESP_SENT

    def _fresh(self, payload, now):
        key = bytes(payload)
        if now - self.recent.get(key, -1e9) < 120.0:
            return False
        self.recent[key] = now
        return True

    async def received(self):
        frames, self.pending = self.pending + await self.link.frames(), []
        out = []
        now = time.monotonic()
        if len(self.recent) > 256:
            self.recent = {k: t for k, t in self.recent.items() if now - t < 120.0}
        if len(self.own) > 256:
            self.own = {k: t for k, t in self.own.items() if now - t < 120.0}
        for frame in frames:
            if len(frame) > 4 and frame[0] == PUSH_RAW_DATA:
                if frame[4:6] == OTA_MAGIC:
                    self.ota_passed += 1
                if self._fresh(frame[4:], now):
                    out.append((frame[4:], struct.unpack("b", frame[1:2])[0] / 4.0, struct.unpack("b", frame[2:3])[0]))
            elif len(frame) > 3 and frame[0] == PUSH_LOG_RX:
                self.air.append(len(frame) - 3)
                payload = ota_payload(frame[3:])
                if payload is not None and now - self.own.get(bytes(payload), -1e9) >= 120.0:
                    self.ota_heard += 1
                    if self._fresh(payload, now):
                        out.append((payload, struct.unpack("b", frame[1:2])[0] / 4.0, struct.unpack("b", frame[2:3])[0]))
            elif len(frame) >= 33 and frame[0] in (PUSH_ADVERT, PUSH_NEW_ADVERT):
                self.heard.append((frame[1:33], frame[33] if frame[0] == PUSH_NEW_ADVERT and len(frame) > 33 else None))
            elif len(frame) >= 9 and frame[0] == PUSH_PATH_DISCOVERY:
                hop_size, hops = (frame[8] >> 6) + 1, frame[8] & 63
                if len(frame) >= 9 + hop_size * hops:
                    self.paths.append((frame[2:8], frame[9:9 + hop_size * hops], hop_size))
        return out


def ota_payload(raw):
    if len(raw) < 2:
        return None
    header = raw[0]
    route, kind = header & 0x03, (header >> 2) & 0x0F
    if kind != RAW_CUSTOM or route not in (2, 3) or header >> 6:
        return None
    pos = 5 if route == 3 else 1
    if len(raw) <= pos or raw[pos] >> 6 == 3 or raw[pos] & 63:
        return None
    payload = raw[pos + 1:]
    return payload if payload[:2] == OTA_MAGIC else None


def find_contact(contacts, wanted):
    wanted = wanted.strip().lower()
    hits = [c for c in contacts if c["key"].hex().startswith(wanted)] or [c for c in contacts if c["name"].lower() == wanted]
    if not hits:
        hits = [c for c in contacts if wanted in c["name"].lower()]
    if len(hits) != 1:
        names = ", ".join(c["name"] for c in hits) or "none"
        raise SystemExit(f"'{wanted}' does not match exactly one contact of the companion (matches: {names}).")
    return hits[0]


def hops_text(path, hop_size):
    return " > ".join(path[i:i + hop_size].hex() for i in range(0, len(path), hop_size))


def fit_route(companion, path, hop_size):
    if hop_size > 1 and companion.version < WIDE_HOPS_VERSION:
        return b"".join(path[i:i + 1] for i in range(0, len(path), hop_size)), 1
    return path, hop_size


async def learn_route(companion, finder, key, contact, max_hops, report, providers):
    found = await companion.advert_path(key)
    if found is None and contact is not None and contact["known"] and contact["path"]:
        found = (contact["path"], contact["hop_size"])
    if found is None or not found[0] or len(found[0]) // found[1] > max_hops:
        return
    path, hop_size = fit_route(companion, *found)
    if finder.route(key[:4], path, hop_size):
        name = companion.names.get(key[:4].hex(), key[:4].hex())
        report(companion, providers, False, f"Route to {name}: via {hops_text(path, hop_size)}")


async def serve(link, packages, budget_ppm, offer_min, offer_max, report, every=5.0, key_id=None, resolve=None, max_hops=MAX_HOPS, routes=(), mine=None,
                budget_max=None, settings=None, absent=None):
    from mcota_provider import Budget, Finder, Provider, Settings, Watcher, lora_airtime_ms, NODE_FETCHING, NODE_COMPLETE
    companion = Companion(link)
    await companion.start()
    contacts = await companion.contacts()
    companion.names = {c["key"][:4].hex(): c["name"] for c in contacts}
    companion.keys = {c["key"][:4].hex(): c["key"] for c in contacts}
    companion.positions = {c["key"][:4].hex(): (c["lat"], c["lon"]) for c in contacts if c["lat"] is not None}
    companion.types = {c["key"][:4].hex(): c["type"] for c in contacts}
    companion.contact_list = contacts
    repeaters = {c["key"]: c for c in contacts if c["type"] == TYPE_REPEATER}
    budget = Budget(budget_ppm, time.monotonic, budget_max)
    airtime = lambda n: lora_airtime_ms(n, companion.sf, companion.bw, companion.cr)
    companion.budget = budget
    companion.watcher = Watcher()
    started = time.monotonic()
    blob, blob_at, nudged, refreshed = None, -SETTINGS_RELOAD, {}, {}

    def provider_for(manifest, blocks, route=None):
        extra = {"target": route["target"], "hops": [route["path"][i:i + route["hop_size"]] for i in range(0, len(route["path"]), route["hop_size"])],
                 "hop_size": route["hop_size"]} if route else {}
        provider = Provider(manifest, blocks, companion.public_key[:4], airtime, budget_ppm=budget_ppm, offer_min=offer_min, offer_max=offer_max, budget=budget, **extra)
        provider.answer_pings = finder is None
        return provider

    finder = Finder(companion.public_key[:4], key_id, airtime, budget, least=offer_min / 2, most=offer_max) if key_id else None
    providers = [provider_for(manifest, blocks) for manifest, blocks in packages]
    companion.finder = finder
    companion.states = {}
    pending = []
    report(companion, providers, True)
    fixed = {target for target, _, _ in routes}
    if routes and not finder:
        raise SystemExit("--route needs packages with exactly one key")
    for target, path, hop_size in routes:
        path, hop_size = fit_route(companion, path, hop_size)
        finder.route(target, path, hop_size)
        report(companion, providers, False, f"Route to {companion.names.get(target.hex(), target.hex())}: via {hops_text(path, hop_size)} (by hand)")
    def own(key):
        wanted = mine() if mine else ()
        return not wanted or key[:4].hex() in wanted

    if finder and max_hops > 0:
        for key, contact in repeaters.items():
            if key[:4] not in fixed and own(key):
                await learn_route(companion, finder, key, contact, max_hops, report, providers)
                await asyncio.sleep(0.2)
    last, turn = 0.0, 0
    searched, search_at = {}, time.monotonic() + 20.0
    asked_now = set()
    dropped = 0
    try:
        while True:
            now = time.monotonic()
            if settings and now - blob_at >= SETTINGS_RELOAD:
                blob_at = now
                fresh = await asyncio.to_thread(settings)
                if fresh != blob:
                    blob = fresh
                    companion.settings = Settings(blob, companion.public_key[:4], airtime, budget, least=offer_min, most=offer_max) if blob else None
                    nudged.clear()
            for payload, snr, rssi in await companion.received():
                peer = bytes(payload[8:12]) if len(payload) >= 12 and payload[2] == 2 else None
                served = {p.campaign for p in providers if peer and p.target == peer}
                routed = bool(peer and finder and peer in fixed and peer.hex() in finder.routes)
                if routed and bytes(payload[12:20]) not in served:
                    for open_one in [p for p in providers if not p.target and p.campaign == bytes(payload[12:20])][:1]:
                        providers.append(provider_for(open_one.manifest, open_one.blocks, finder.routes[peer.hex()]))
                        report(companion, providers, False, f"{companion.names.get(peer.hex(), peer.hex())}: asks for the update, answering via {hops_text(finder.routes[peer.hex()]['path'], finder.routes[peer.hex()]['hop_size'])}")
                for provider in providers:
                    if not provider.target and (routed or provider.campaign in served):
                        continue
                    provider.receive(payload, snr, rssi)
                companion.watcher.observe(payload)
                if companion.settings:
                    companion.settings.receive(payload)
                hello = finder.receive(payload, snr, rssi) if finder else None
                if hello is None and finder and finder.answered in asked_now:
                    hello = finder.seen[finder.answered]
                if hello is not None:
                    asked_now.discard(hello["id"])
                    finder.answered = None
                if hello and resolve:
                    hello["name"] = companion.names.get(hello["id"], "")
                    companion.states[hello["id"]] = "checking"
                    pending.append((hello, asyncio.ensure_future(asyncio.to_thread(resolve, hello, companion.states))))
            lengths, companion.air = companion.air, []
            for length in lengths:
                budget.heard(airtime(length))
            actions, companion.actions = companion.actions, []
            for action, value in actions:
                if action == "query" and finder:
                    route = finder.refresh(value, 2.0)
                    asked_now.add(value)
                    report(companion, providers, False, f"Asking {companion.names.get(value, value)} " + (f"via {hops_text(route['path'], route['hop_size'])}" if route else "directly, no route known"))
                elif action == "ask_all" and finder:
                    finder.ask_again(3.0)
                elif action == "settings":
                    blob_at = -SETTINGS_RELOAD
                    nudged.clear()
                    refreshed.clear()
                    if companion.settings:
                        companion.settings.announce()
                elif action == "discover" and finder:
                    key = next((k for k in repeaters if k[:4].hex() == value), None)
                    if key is None:
                        report(companion, providers, False, f"Path discovery: {value} is not among the contacts of the companion")
                    else:
                        searched[key] = time.monotonic()
                        name = companion.names.get(value, value)
                        if await companion.discover(key):
                            report(companion, providers, False, f"Discovering the route to {name}")
                        else:
                            report(companion, providers, False, f"Path discovery to {name}: the companion refused it ({companion.last_error or 'no answer'})")
                elif action == "route" and finder:
                    target, path, hop_size = value
                    path, hop_size = fit_route(companion, path, hop_size)
                    fixed.add(target)
                    if path:
                        finder.route(target, path, hop_size)
                    else:
                        finder.routes.pop(target.hex(), None)
                    finder.refresh(target.hex(), 2.0)
                    report(companion, providers, False, f"Route to {companion.names.get(target.hex(), target.hex())}: " + (f"via {hops_text(path, hop_size)} (by hand)" if path else "direct (by hand)"))
                elif action == "reboot":
                    report(companion, providers, False, "Companion: restarting it, the program connects again in about 30 s")
                    await companion.link.write(bytes([CMD_REBOOT]) + b"reboot")
                    await asyncio.sleep(1.0)
                    raise SystemExit("The companion restarts.")
                elif action == "cli":
                    value["tell"] = lambda note: report(companion, providers, False, "Command to " + note)
                    value["result"] = await remote_command(companion, value)
                    value["done"].set()
            for ident, hello in list(finder.seen.items()) if finder else []:
                sender = companion.settings
                if sender and hello.get("config") is not None and hello["config"] < sender.revision and now - nudged.get(ident, -1e9) >= offer_min * BUSY_QUERY_GAPS:
                    nudged[ident] = now
                    route = hello.get("route")
                    if route:
                        sender.push(ident, route["path"], route["hop_size"], 0.0)
                    else:
                        sender.announce()
                    report(companion, providers, False, f"{companion.names.get(ident, ident)}: gets the settings revision {sender.revision} (has {hello['config']})")
                    refreshed[ident] = now
                due = None
                if hello.get("loader") in (1, 2):
                    due = hello["at"] + offer_min * 2
                elif hello.get("node") == NODE_COMPLETE and hello.get("apply_in") is not None:
                    due = hello["at"] + hello["apply_in"] + offer_min * 2
                elif hello.get("node") == NODE_FETCHING and hello.get("from") and hello["from"] != companion.public_key[:4].hex():
                    due = hello["at"] + offer_min * STATUS_GAPS
                elif sender and hello.get("config") is not None and hello["config"] < sender.revision:
                    due = hello["at"] + offer_min * STATUS_GAPS
                if due is not None and hello.get("route") and finder.now() >= due and now - refreshed.get(ident, -1e9) >= offer_min * 2:
                    refreshed[ident] = now
                    finder.refresh(ident, 2.0, False)
            if absent and resolve and finder and now - started >= ABSENT_AFTER:
                for ident, virtual in absent().items():
                    if ident in finder.seen or ident in companion.absent:
                        continue
                    companion.absent[ident] = virtual
                    companion.states[ident] = "checking"
                    pending.append((virtual, asyncio.ensure_future(asyncio.to_thread(resolve, virtual, companion.states))))
            heard, companion.heard = companion.heard, []
            for key, kind in heard:
                if finder and max_hops > 0 and key[:4] not in fixed and (kind == TYPE_REPEATER or key in repeaters) and own(key):
                    await learn_route(companion, finder, key, repeaters.get(key), max_hops, report, providers)
            found, companion.paths = companion.paths, []
            for prefix, path, hop_size in found:
                key = next((k for k in repeaters if k[:6] == prefix), None)
                if key is None or not finder or key[:4] in fixed:
                    continue
                name = companion.names.get(key[:4].hex(), key[:4].hex())
                if not path:
                    report(companion, providers, False, f"Path discovery: {name} is directly reachable")
                elif len(path) // hop_size > max_hops:
                    report(companion, providers, False, f"Path discovery: {name} is {len(path) // hop_size} hops away, that is too far")
                else:
                    path, hop_size = fit_route(companion, path, hop_size)
                    finder.route(key[:4], path, hop_size)
                    finder.ask_again(3.0)
                    report(companion, providers, False, f"Route to {name}: via {hops_text(path, hop_size)} (discovered)")
            wanted = mine() if mine else ()
            if finder and max_hops > 0 and wanted and time.monotonic() >= search_at and not any(p.busy() for p in providers):
                now = time.monotonic()
                for key in repeaters:
                    ident = key[:4].hex()
                    if ident not in wanted or ident in finder.seen or ident in finder.routes or key[:4] in fixed or now - searched.get(key, -DISCOVER_AGAIN) < DISCOVER_AGAIN:
                        continue
                    searched[key] = now
                    search_at = now + DISCOVER_GAP
                    if await companion.discover(key):
                        report(companion, providers, False, f"Discovering the route to {companion.names.get(ident, ident)}")
                    else:
                        report(companion, providers, False, f"Path discovery to {companion.names.get(ident, ident)}: the companion refused it ({companion.last_error or 'no answer'})")
                    break
            for item in list(pending):
                hello, task = item
                if not task.done():
                    continue
                pending.remove(item)
                try:
                    result = task.result()
                except SystemExit as error:
                    result = str(error)
                except Exception as error:
                    result = f"Error: {error}"
                name = companion.names.get(hello["id"], hello["id"])
                if isinstance(result, str):
                    companion.states[hello["id"]] = result
                    report(companion, providers, False, f"{name}: {result}")
                else:
                    manifest, blocks, text = result
                    route = hello.get("route")
                    if hello.get("virtual"):
                        text = text.replace("gets ", "is not reachable, offering ", 1) + " for repeaters that carry it there"
                    companion.states[hello["id"]] = text
                    if route:
                        if all(p.manifest != manifest or p.target != route["target"] for p in providers):
                            providers.append(provider_for(manifest, blocks, route))
                            providers[-1].offer_at = time.monotonic() + 1.0
                        else:
                            for known in providers:
                                if known.manifest == manifest and known.target == route["target"] and hello.get("node") != NODE_FETCHING:
                                    known.invite()
                        text += f", via {hops_text(route['path'], route['hop_size'])}"
                    elif all(p.manifest != manifest or p.target for p in providers):
                        providers.append(provider_for(manifest, blocks))
                        providers[-1].offer_at = time.monotonic() + 1.0
                    else:
                        for known in providers:
                            if known.manifest == manifest and not known.target and hello.get("node") != NODE_FETCHING:
                                known.invite()
                    report(companion, providers, False, f"{name}: {text}")
            sent = time.monotonic() < companion.hold
            if not sent and finder and finder.pongs:
                answer = finder.poll()
                if answer is not None:
                    if not await companion.send_raw(*answer):
                        report(companion, providers, False, f"Companion: {companion.last_error}")
                    sent = True
            if not sent and finder and any(p.busy() for p in providers) and (finder.quiet() >= offer_max or finder.due()):
                asked = finder.poll()
                if asked is not None:
                    if not await companion.send_raw(*asked):
                        report(companion, providers, False, f"Companion: {companion.last_error}")
                    sent = True
            if not sent and companion.settings:
                part = companion.settings.poll()
                if part is not None:
                    if not await companion.send_raw(*part):
                        report(companion, providers, False, f"Companion: {companion.last_error}")
                    sent = True
            for step in range(0 if sent else len(providers)):
                provider = providers[(turn + step) % len(providers)]
                packet = provider.poll()
                if packet is None:
                    continue
                turn = (turn + step + 1) % len(providers)
                if not await companion.send_raw(packet, provider.last_path, provider.hop_size):
                    report(companion, providers, False, f"Companion: {companion.last_error}")
                sent = True
                break
            if not sent and finder and not any(p.busy() for p in providers):
                asked = finder.poll()
                if asked is not None and not await companion.send_raw(*asked):
                    report(companion, providers, False, f"Companion: {companion.last_error}")
            lost = companion.ota_heard - companion.ota_passed
            if lost >= max(DROP_WARN, dropped * 2):
                dropped = lost
                report(companion, providers, False, f"Companion: of {companion.ota_heard} update packets it received it passed on only {companion.ota_passed}. "
                       "Its packet memory is probably full, so answers to logins and commands get lost too. The program reads update packets from its receive log instead. Restarting the companion helps")
            if time.monotonic() - last > every:
                last = time.monotonic()
                report(companion, providers, False)
            await asyncio.sleep(0.05)
    finally:
        await link.close()


async def remote_command(companion, request):
    key = next((c["key"] for c in companion.contact_list if c["key"][:4].hex() == request["id"]), None)
    if key is None:
        return {"error": f"{request['id']} is not among the contacts of the companion"}
    name = companion.names.get(request["id"], request["id"])
    if not await companion.login(key, request["password"]):
        if getattr(companion, "login_flood", True):
            return {"error": f"Login to {name} failed (password or range)"}
        await companion.link.write(bytes([CMD_RESET_PATH]) + key)
        await companion._wait((RESP_OK, RESP_ERR), 3.0)
        if not await companion.login(key, request["password"]):
            return {"error": f"Login to {name} failed, also by flood (password or range)"}
    replies = []
    tell = request.get("tell")
    for text in request["commands"]:
        reply = await companion.command(key, text, tell=(lambda note, text=text: tell(f"{name}, {text}: {note}")) if tell else None)
        replies.append({"command": text, "reply": reply if reply is not None else companion.note or "no reply"})
    return {"name": name, "replies": replies}


async def with_companion(link, action):
    companion = Companion(link)
    await companion.start()
    try:
        return await action(companion)
    finally:
        await link.close()


async def known_ble():
    import shutil
    tool = shutil.which("bluetoothctl")
    if not tool:
        return []
    try:
        proc = await asyncio.create_subprocess_exec(tool, "devices", "Connected", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        text, _ = await asyncio.wait_for(proc.communicate(), 5.0)
    except (OSError, asyncio.TimeoutError):
        return []
    out = []
    for line in text.decode(errors="replace").splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3 and parts[0] == "Device":
            out.append((parts[1], parts[2]))
    return out


async def scan_ble(seconds=6.0):
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    out = []
    for device, adv in found.values():
        services = [u.lower() for u in (adv.service_uuids or [])]
        name = adv.local_name or device.name or ""
        if "6e400001-b5a3-f393-e0a9-e50e24dcca9e" in services or name.lower().startswith("meshcore"):
            out.append((device.address, name, adv.rssi))
    return out
