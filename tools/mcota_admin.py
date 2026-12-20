import argparse
import base64
import collections
import os
import threading
import time

import mcota_build

INSTALL_TYPES = (".zip", ".uf2", ".bin")
RETRY = 30.0


class Restart(Exception):
    pass


output = threading.local()
_say = mcota_build.say


def say(text):
    _say(text)
    sink = getattr(output, "sink", None)
    if sink is not None:
        sink.append(text)


mcota_build.say = say
if not getattr(mcota_build.build_version, "locked", False):
    _build_lock = threading.Lock()
    _build_version = mcota_build.build_version

    def build_version(*args, **kwargs):
        with _build_lock:
            return _build_version(*args, **kwargs)

    build_version.locked = True
    mcota_build.build_version = build_version


def load_config(home):
    import mcota_menu
    return mcota_menu.load_config(home)


def save_config(home, data):
    import mcota_menu
    mcota_menu.save_config(home, data)


def number(value, low, high, name):
    try:
        value = float(str(value).replace(",", "."))
    except ValueError:
        raise ValueError(f"{name}: please enter a number.")
    if not low <= value <= high:
        raise ValueError(f"{name}: allowed are {low:g} to {high:g}.")
    return value


class Admin:
    def __init__(self, args, main, web, shared):
        self.args = args
        self.main = main
        self.home = os.path.abspath(args.dir)
        self.cache = os.path.join(self.home, "cache")
        self.web = web
        self.shared = shared
        self.problem = None
        self.running = False
        self.use_config = not (args.serial or args.ble)
        self.program_restart = False
        self.jobs = collections.OrderedDict()
        self.update_found = None
        self.lock = threading.Lock()

    def link_state(self):
        port = self.args.serial or self.args.ble or ""
        return {"port": port, "kind": "serial" if self.args.serial else "ble" if self.args.ble else "", "running": self.running,
                "problem": self.problem, "program_restart": self.program_restart}

    def jobs_state(self):
        with self.lock:
            return [dict(job, lines=list(job["lines"][-12:])) for job in reversed(self.jobs.values())]

    def queue(self, action, value=""):
        queue = self.shared.get("queue")
        if queue is None or not self.running:
            raise ValueError("The companion is not connected right now.")
        queue.append((action, value))

    def companion(self):
        live = self.shared.get("live") or {}
        return live.get("companion") if self.running else None

    def start_job(self, title, work):
        with self.lock:
            ident = f"{int(time.time() * 1000) % 100000000:08d}"
            job = {"id": ident, "title": title, "state": "running", "lines": [], "files": [], "error": "", "started": int(time.time())}
            self.jobs[ident] = job
            while len(self.jobs) > 8:
                self.jobs.popitem(last=False)

        def runner():
            output.sink = job["lines"]
            try:
                job["files"] = work() or []
                job["state"] = "done"
            except SystemExit as error:
                job["state"], job["error"] = "failed", str(error)
            except Exception as error:
                job["state"], job["error"] = "failed", f"{type(error).__name__}: {error}"
            finally:
                output.sink = None

        threading.Thread(target=runner, daemon=True).start()
        return {"job": ident}

    def known(self, fresh=False):
        return mcota_build.releases(self.cache, fresh=fresh) or []

    def released(self, known):
        allowed = mcota_build.allowed_versions(self.home)
        if allowed is not None:
            return set(allowed), False
        built = set()
        for board in mcota_build.firmware_boards(self.home):
            for label in mcota_build.firmware_labels(self.home, board):
                parsed = mcota_build.parse_label(label)
                if parsed and not parsed[2]:
                    built.add(parsed[0])
        if known:
            built.add(known[-1][0])
        return built, True

    def setup(self):
        config = load_config(self.home)
        known = self.known()
        released, implicit = self.released(known)
        settings = mcota_build.load_settings(self.home)
        try:
            blob = self.main.settings_package(self.home)
            settings_note = f"{len(blob)} of {self.main.SETTINGS_MAX} bytes" if blob else ""
        except SystemExit as error:
            settings_note = str(error)
        key = mcota_build.public_key(self.home)
        builds = []
        for board in sorted(mcota_build.firmware_boards(self.home)):
            for label in sorted(mcota_build.firmware_labels(self.home, board), key=self.main.natural):
                builds.append({"board": board, "label": label})
        install = []
        folder = os.path.join(self.home, "install")
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            path = os.path.join(folder, name)
            if name.endswith(INSTALL_TYPES) and os.path.isfile(path):
                install.append({"name": name, "size": os.path.getsize(path), "time": int(os.path.getmtime(path))})
        install.sort(key=lambda item: -item["time"])
        mine = self.main.load_repeaters(self.home)
        contacts = []
        companion = self.companion()
        for contact in getattr(companion, "contact_list", []) or []:
            if contact["type"] == 2:
                ident = contact["key"][:4].hex()
                contacts.append({"id": ident, "name": contact["name"], "mine": ident in mine, "route": contact["known"],
                                 "path": " > ".join(contact["path"][i:i + contact["hop_size"]].hex() for i in range(0, len(contact["path"]), contact["hop_size"] or 1)) if contact["known"] else ""})
        contacts.sort(key=lambda c: c["name"].lower())
        custom = mcota_build.load_custom(self.home)
        ports = []
        try:
            from serial.tools import list_ports
            ports = [{"port": p.device, "text": f"{p.description} {p.serial_number or ''}".strip()} for p in list_ports.comports() if p.vid is not None]
        except Exception:
            pass
        from mcota_version import VERSION
        return {
            "config": {"serial": config["serial"], "ble": config["ble"], "airtime": config["airtime"] or (5.0 if config["test"] else 0.5),
                       "airtime_max": max(config.get("airtime_max") or 5.0, config["airtime"] or 0.5), "test": bool(config["test"]), "hops": config.get("hops", 2),
                       "web": config.get("web") or 0, "wide": config.get("listen") == "0.0.0.0", "password": bool(config.get("web_password"))},
            "ports": ports,
            "versions": [{"version": v, "commit": c, "released": v in released} for v, c in known[-12:]],
            "versions_note": "" if known else mcota_build.releases_problem(),
            "implicit": implicit,
            "builds": builds, "install": install,
            "settings": {"revision": settings["config"], "build": settings["revision"], "presets": settings["presets"], "note": settings_note,
                         "known": [{"key": k, "text": t} for k, t in mcota_build.KNOWN_SETTINGS]},
            "contacts": contacts,
            "key": {"id": self.main.key_id(key).hex() if key else "", "public": key.hex() if key else "",
                    "retired": [entry["id"] for entry in mcota_build.retired_keys(self.home)]},
            "custom": {"source": custom["source"], "default": mcota_build.DEFAULT_SOURCE, "flags": custom["flags"], "local": mcota_build.local_versions(self.home)},
            "program": {"version": VERSION, "packaged": bool(getattr(__import__("sys"), "frozen", False)), "found": self.update_found},
            "folder": self.home,
        }

    def release(self, payload):
        version = str(payload.get("version", ""))
        known = self.known()
        if version not in {v for v, _ in known}:
            raise ValueError(f"{version} is not a known version.")
        released, _ = self.released(known)
        if payload.get("on"):
            released.add(version)
        else:
            released.discard(version)
        mcota_build.save_allowed(self.home, released)
        if self.running:
            self.queue("ask_all")
        return {"ok": True}

    def refresh_versions(self, payload):
        if not self.known(fresh=True):
            raise ValueError(mcota_build.releases_problem())
        return {"ok": True}

    def devices(self, payload):
        version = str(payload.get("version", ""))
        commit = dict(self.known()).get(version)
        if not commit:
            raise ValueError(f"{version} is not a known version.")
        names = mcota_build.catalog(self.cache, commit)
        out = []
        for name in sorted(names, key=str.lower):
            state, text = mcota_build.support(name, names[name])
            out.append({"name": name, "mcu": names[name].get("mcu", ""), "ok": state != "missing", "text": text})
        return {"devices": out}

    def build(self, payload):
        version, device, test = str(payload.get("version", "")), str(payload.get("device", "")), bool(payload.get("test"))
        commit = dict(self.known()).get(version)
        if not commit:
            raise ValueError(f"{version} is not a known version.")
        names = mcota_build.catalog(self.cache, commit)
        if device not in names:
            raise ValueError(f"{device} is not a device of {version}.")
        if mcota_build.support(device, names[device])[0] == "missing":
            raise ValueError(f"meshcore-ota cannot build {device} yet: {mcota_build.support(device, names[device])[1]}.")
        home = self.home

        def work():
            board, label, path, _ = mcota_build.build_version(device, version, commit, home, test, False)
            files = [os.path.basename(file) for _, file in mcota_build.install_files(mcota_build.find_target(device, home, commit), home, device, label)]
            say(f"Done: {device} {label}. The base firmware is {os.path.basename(path)}.")
            return [name for name in files if os.path.exists(os.path.join(home, "install", name))]

        if payload.get("release"):
            released, _ = self.released(self.known())
            mcota_build.save_allowed(home, released | {version})
        return self.start_job(f"Build {device} {version}", work)

    def presets(self, payload):
        presets = payload.get("presets")
        if not isinstance(presets, list) or len(presets) > 8:
            raise ValueError("At most 8 presets.")
        clean = []
        for preset in presets:
            if not isinstance(preset, dict) or not isinstance(preset.get("values", {}), dict):
                raise ValueError("Invalid preset.")
            entry = {"name": str(preset.get("name", "")).strip().lower(), "values": {str(k).strip(): str(v).strip() for k, v in preset.get("values", {}).items() if str(v).strip()}}
            mcota_build.check_preset(entry)
            clean.append(entry)
        if len({p["name"] for p in clean}) != len(clean):
            raise ValueError("Two presets have the same name.")
        data = mcota_build.load_settings(self.home)
        before = data["presets"]
        data["presets"] = clean
        mcota_build.save_settings(self.home, data)
        try:
            mcota_build.load_settings(self.home)
            self.main.settings_package(self.home)
        except SystemExit:
            data = mcota_build.load_settings(self.home)
            data["presets"] = before
            mcota_build.save_settings(self.home, data)
            raise
        if self.running:
            self.queue("settings")
        return {"ok": True}

    def send_settings(self, payload):
        self.queue("settings")
        return {"ok": True}

    def add_contacts(self, payload):
        companion = self.companion()
        names = {c["key"][:4].hex(): c["name"] for c in getattr(companion, "contact_list", []) or []}
        mine = self.main.load_repeaters(self.home)
        for ident in payload.get("ids", []):
            ident = str(ident).lower()
            if ident in names and ident not in mine:
                mine[ident] = {"name": names[ident], "firmware": "", "seen": 0}
        self.main.save_repeaters(self.home, mine)
        return {"ok": True}

    def discover(self, payload):
        self.queue("discover", str(payload.get("id", "")).lower())
        return {"ok": True}

    def route(self, payload):
        ident, hops = str(payload.get("id", "")).strip().lower(), str(payload.get("hops", "")).strip().lower()
        if hops in ("", "direct", "0"):
            try:
                target = bytes.fromhex(ident)
            except ValueError:
                raise ValueError("The ID needs 8 hex characters.")
            if len(target) != 4:
                raise ValueError("The ID needs 8 hex characters.")
            self.queue("route", (target, b"", 1))
            self.main.save_route(self.home, target.hex(), "")
        else:
            route = self.main.parse_routes([f"{ident}={hops}"], 2)[0]
            self.queue("route", route)
            self.main.save_route(self.home, route[0].hex(), ",".join(route[1][i:i + route[2]].hex() for i in range(0, len(route[1]), route[2])))
        return {"ok": True}

    def ask_all(self, payload):
        self.queue("ask_all")
        return {"ok": True}

    def reboot(self, payload):
        self.queue("reboot")
        return {"ok": True}

    def cli(self, payload):
        commands = [line.strip() for line in str(payload.get("commands", "")).splitlines() if line.strip()][:8]
        if not commands:
            raise ValueError("Please enter a command.")
        request = {"id": str(payload.get("id", "")).lower(), "password": str(payload.get("password", "")), "commands": commands,
                   "done": threading.Event(), "result": None}
        self.queue("cli", request)
        if not request["done"].wait(180.0 + 120.0 * len(commands)):
            raise ValueError("No result from the companion in time.")
        if request["result"].get("error"):
            raise ValueError(request["result"]["error"])
        return request["result"]

    def link(self, payload):
        config = load_config(self.home)
        kind, port = str(payload.get("kind", "")), str(payload.get("port", "")).strip()
        if kind not in ("serial", "ble") or not port:
            raise ValueError("Please choose a port or enter one.")
        config["serial"], config["ble"] = (port, "") if kind == "serial" else ("", port)
        config["airtime"] = number(payload.get("airtime", 0.5), 0.05, 5.0, "Airtime")
        config["airtime_max"] = max(config["airtime"], number(payload.get("airtime_max", 5.0), 0.05, 5.0, "Upper limit"))
        config["test"] = bool(payload.get("test"))
        config["hops"] = int(number(payload.get("hops", 2), 0, 2, "Hops"))
        save_config(self.home, config)
        self.use_config = True
        self.problem = None
        self.shared["restart"].set()
        return {"ok": True}

    def reconnect(self, payload):
        self.problem = None
        self.shared["restart"].set()
        return {"ok": True}

    def scan(self, payload):
        import asyncio
        import mcota_companion
        try:
            found = asyncio.run(mcota_companion.scan_ble())
            known = asyncio.run(mcota_companion.known_ble())
        except Exception as error:
            raise ValueError(f"Bluetooth scan not possible: {error}")
        out = [{"port": address, "text": f"{name} {rssi} dBm"} for address, name, rssi in found]
        out += [{"port": address, "text": f"{name} (connected to this computer)"} for address, name in known if address not in {o["port"] for o in out}]
        return {"ble": out}

    def key_import(self, payload):
        try:
            data = base64.b64decode(str(payload.get("data", "")), validate=True)
        except ValueError:
            raise ValueError("The file could not be read.")
        if not data or len(data) > 4096:
            raise ValueError("The file could not be read.")
        path = os.path.join(self.home, "keys", ".import")
        with open(path, "wb") as fh:
            fh.write(data)
        try:
            lines = self.main.import_key(self.home, path)
        finally:
            os.remove(path)
        if self.running:
            self.shared["restart"].set()
        return {"lines": lines}

    def custom(self, payload):
        data = mcota_build.load_custom(self.home)
        before = {"source": data["source"], "flags": dict(data["flags"])}
        if "source" in payload:
            source = str(payload["source"]).strip()
            data["source"] = mcota_build.DEFAULT_SOURCE if source in ("", "default") else source
        if payload.get("device"):
            flags = str(payload.get("flags", "")).strip()
            if flags and flags != "-":
                data["flags"][str(payload["device"]).strip()] = flags
            else:
                data["flags"].pop(str(payload["device"]).strip(), None)
        try:
            mcota_build.save_custom(self.home, data)
        except SystemExit:
            mcota_build.save_custom(self.home, before)
            raise
        return {"ok": True}

    def web_config(self, payload):
        config = load_config(self.home)
        config["web"] = int(number(payload.get("port", 8080), 0, 65535, "Port"))
        config["listen"] = "0.0.0.0" if payload.get("wide") else "127.0.0.1"
        if payload.get("password") is not None:
            config["web_password"] = str(payload["password"])
        save_config(self.home, config)
        self.program_restart = True
        return {"ok": True}

    def program_check(self, payload):
        import mcota_update
        self.update_found = mcota_update.check()
        return {"found": self.update_found}

    def program_install(self, payload):
        import mcota_update
        found = self.update_found or mcota_update.check()
        if not found:
            raise ValueError("No newer version found, or GitHub cannot be reached right now.")
        mcota_update.install(found)
        self.program_restart = True
        return {"ok": True, "text": f"Version {found['version']} is installed. Please restart the program."}

    def repeater_save(self, payload):
        return self.main.repeater_actions(self.home, [])["repeater"](payload)

    def repeater_remove(self, payload):
        return self.main.repeater_actions(self.home, [])["remove"](payload)

    def query(self, payload):
        self.queue("query", str(payload.get("id", "")).lower())
        return {"ok": True}

    def file(self, name):
        if name == "public.txt":
            path = os.path.join(self.home, "keys", "public.txt")
        elif name.startswith("install/") and "/" not in name[8:] and "\\" not in name[8:] and name.endswith(INSTALL_TYPES):
            path = os.path.join(self.home, "install", name[8:])
        else:
            return None
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            return fh.read(), os.path.basename(path)

    def handlers(self):
        return {"release": self.release, "versions": self.refresh_versions, "devices": self.devices, "build": self.build, "presets": self.presets,
                "send_settings": self.send_settings, "add_contacts": self.add_contacts, "discover": self.discover, "route": self.route, "ask_all": self.ask_all, "reboot": self.reboot,
                "cli": self.cli, "link": self.link, "reconnect": self.reconnect, "scan": self.scan, "key_import": self.key_import, "custom": self.custom,
                "web_config": self.web_config, "program_check": self.program_check, "program_install": self.program_install,
                "repeater": self.repeater_save, "remove": self.repeater_remove, "query": self.query}


def apply_config(args, home):
    config = load_config(home)
    args.serial, args.ble = config["serial"] or None, config["ble"] or None
    args.airtime = config["airtime"]
    args.airtime_max = config.get("airtime_max")
    args.test = bool(config["test"])
    args.hops = config.get("hops", 2)


def run(args, main):
    import mcota_fleet
    import mcota_web
    from mcota_version import VERSION
    home = os.path.abspath(args.dir)
    if not os.path.exists(os.path.join(home, "keys", "signing.key")):
        main.cmd_init(argparse.Namespace(dir=home))
    config = load_config(home)
    port = args.web or config.get("web") or 8080
    listen = args.listen or config.get("listen") or "127.0.0.1"
    password = args.web_password or config.get("web_password") or None
    web = mcota_web.Web(listen, port, password)
    shared = {"web": web, "log": collections.deque(maxlen=40), "restart": threading.Event(), "stop": Restart, "queue": None, "live": None}
    admin = Admin(args, main, web, shared)
    shared["link"], shared["jobs"] = admin.link_state, admin.jobs_state
    web.handlers = admin.handlers()
    web.getters = {"setup": admin.setup}
    web.files = admin.file
    started = time.monotonic()

    def idle():
        try:
            ppm = main.airtime_ppm(args)
        except SystemExit:
            ppm = 5000
        state = mcota_fleet.snapshot(None, [], {}, main.load_repeaters(home), shared["log"], ppm, args.test, started, VERSION)
        state["link"], state["jobs"] = admin.link_state(), admin.jobs_state()
        web.state = state

    def note(text):
        shared["log"].appendleft({"time": time.strftime("%H:%M:%S"), "text": text, "level": "warn"})
        print(time.strftime("%H:%M:%S"), text, flush=True)

    idle()
    try:
        web.start()
    except OSError as error:
        raise SystemExit(f"The web interface cannot use port {port}: {error}")
    print(f"Web interface: {web.address()}", flush=True)
    args.shared = shared
    try:
        while True:
            shared["restart"].clear()
            if admin.use_config:
                apply_config(args, home)
            else:
                main.fill_from_config(args)
            if not args.serial and not args.ble:
                admin.problem = "No companion chosen yet. Choose it under Setup, Companion connection."
                wait = None
            else:
                admin.problem = None
                admin.running = True
                try:
                    main.cmd_update(args)
                    wait = RETRY
                except Restart:
                    continue
                except SystemExit as error:
                    admin.problem = str(error) or "The connection to the companion ended."
                    wait = RETRY
                except Exception as error:
                    admin.problem = f"The companion cannot be reached: {error or type(error).__name__}"
                    wait = RETRY
                finally:
                    admin.running = False
                    shared["queue"] = None
                note(f"{admin.problem} Trying again in {RETRY:.0f} s.")
            deadline = time.monotonic() + wait if wait else None
            while not shared["restart"].is_set() and (deadline is None or time.monotonic() < deadline):
                idle()
                shared["restart"].wait(1.0)
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        web.stop()
