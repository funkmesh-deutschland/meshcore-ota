import os
import random
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import mcota
from mcota_provider import Budget, Finder, Provider, Settings, Watcher, lora_airtime_ms
import hashlib

fixture, binary = sys.argv[1], sys.argv[2]
manifest, blocks = mcota.read_package(os.path.join(fixture, "update.mcota"))
new = open(os.path.join(fixture, "new.bin"), "rb").read()
failures = 0
routes = []
reports = []
watcher = Watcher()
good_key = hashlib.sha256(open(os.path.join(fixture, "good.pub"), "rb").read()).digest()[:8]


def check(ok, text):
    global failures
    if not ok:
        failures += 1
        print("ERROR:", text)


def run(pub, board, loss, corrupt, target=None, hops=()):
    clock = [0.0]
    rng = random.Random(3)
    provider = Provider(manifest, blocks, bytes.fromhex("a1b2c3d4"), lambda n: 80 + n * 5.6, budget_ppm=50000,
                        offer_min=10.0, offer_max=120.0, now=lambda: clock[0], rng=rng.random, target=target, hops=hops)
    out = os.path.join(fixture, "slot_b.bin")
    proc = subprocess.Popen([binary, os.path.join(fixture, "old.bin"), os.path.join(fixture, pub), board, out],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def command(text):
        proc.stdin.write(text + "\n")
        proc.stdin.flush()
        sent = []
        while True:
            line = proc.stdout.readline().strip()
            if line.startswith("S "):
                sent.append(bytes.fromhex(line[2:]))
            elif line.startswith("V "):
                parts = line.split()
                routes.append((int(parts[1]), parts[2]))
                sent.append(bytes.fromhex(parts[3]))
            else:
                return line, sent

    state = None
    pinged = False
    routes.clear()
    reports.clear()
    watcher.links.clear()
    listener = Finder(bytes.fromhex("a1b2c3d4"), good_key, lambda n: 1.0, Budget(50000, lambda: clock[0]), now=lambda: clock[0], rng=rng.random)
    for step in range(200000):
        clock[0] += 0.1
        line, sent = command("T 100")
        for packet in sent:
            if packet[2] == 8:
                listener.receive(packet)
                reports.append(dict(listener.seen["77010203"]))
            watcher.observe(packet)
            if rng.random() >= loss:
                provider.receive(packet)
        packet = provider.poll()
        if packet is not None and rng.random() >= loss:
            if rng.random() < corrupt and len(packet) > 22:
                pos = 20 + rng.randrange(len(packet) - 20)
                packet = packet[:pos] + bytes([packet[pos] ^ 0x21]) + packet[pos + 1:]
            command("R " + packet.hex())
        if step % 600 == 599:
            state = command("Q")[0].split()
            if state[1] == "2" and state[5] != "1":
                for ping in command("P")[1]:
                    provider.receive(ping)
                pinged = True
            if state[1] == "2" and state[5] == "1":
                break
            if clock[0] > 6 * 3600:
                break
    state = command("Q")[0].split()
    proc.stdin.close()
    proc.wait()
    data = open(out, "rb").read()
    return state, data, provider, clock[0]


state, data, provider, seconds = run("good.pub", "sim_board", float(os.environ.get("LOSS", "0.2")), float(os.environ.get("CORRUPT", "0.02")))
check(state[1] == "2", f"receiver did not complete: {state}")
check(data[:len(new)] == new, "received firmware is wrong")
check(int(state[4]) > 0, "nothing was bundled")
check(state[5] == "1", "ping of the receiver was not answered")
check(provider.sent_ms <= seconds * 1000 * 0.05 + 2000, f"budget exceeded: {provider.sent_ms:.0f} ms in {seconds:.0f} s")
print(f"Provider on the computer: {seconds / 60:.0f} min, {provider.sent} packets sent, {provider.requests} requests, {state[4]} bundles at the receiver")
check([r["node"] for r in reports] == [1, 2], f"the repeater does not report the start and the end of loading by itself: {[r['node'] for r in reports]}")
if len(reports) == 2:
    check(reports[0]["from"] == "a1b2c3d4" and reports[0]["campaign"] == provider.campaign[:4] and reports[0]["pages"] == provider.pages, f"report at the start is wrong: {reports[0]}")
    check(reports[1]["have"] == provider.pages and reports[1]["apply_in"] is None and reports[1]["level"] == 50000 and reports[1]["config"] == 0, f"report at the end is wrong: {reports[1]}")
link = watcher.links.get("77010203")
check(link is not None and link["from"] == "a1b2c3d4" and link["campaign"] == provider.campaign[:4], f"overheard request is not attributed: {link}")

state, data, provider, seconds = run("other.pub", "sim_board", 0.0, 0.0)
check(state[1] == "0" and provider.requests == 0, "receiver with a foreign key sent a request")
state, data, provider, seconds = run("good.pub", "other_board", 0.0, 0.0)
check(state[1] == "0" and provider.requests == 0, "receiver with a different device sent a request")

state, data, provider, seconds = run("good.pub", "sim_board", 0.1, 0.0, target=bytes.fromhex("77010203"), hops=[bytes.fromhex("aabb"), bytes.fromhex("ccdd")])
check(state[1] == "2", f"receiver over 2 hops did not complete: {state}")
check(data[:len(new)] == new, "firmware received over 2 hops is wrong")
check(provider.requests > 0 and routes and all(r == (2, "ccddaabb") for r in routes), f"requests did not use the return route: {routes[:3]}")
print(f"Provider over 2 hops: {seconds / 60:.0f} min, {provider.sent} packets sent, {provider.requests} requests over the return route")

import hashlib


def ask(target=None, path=b"", first=3.0, direct=True):
    clock = [0.0]
    finder = Finder(bytes.fromhex("a1b2c3d4"), hashlib.sha256(open(os.path.join(fixture, "good.pub"), "rb").read()).digest()[:8],
                    lambda n: 80 + n * 5.6, Budget(50000, lambda: clock[0]), first=first, now=lambda: clock[0], rng=random.Random(5).random)
    if target:
        finder.route(target, path, 2)
    proc = subprocess.Popen([binary, os.path.join(fixture, "old.bin"), os.path.join(fixture, "good.pub"), "sim_board", os.path.join(fixture, "slot_b.bin")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    found, back, asked = None, [], []
    for step in range(3000):
        clock[0] += 0.1
        proc.stdin.write("T 100\n"); proc.stdin.flush()
        while True:
            line = proc.stdout.readline().strip()
            if line.startswith("S "):
                found = (finder.receive(bytes.fromhex(line[2:])) if direct else None) or found
            elif line.startswith("V "):
                parts = line.split()
                back.append(parts[2])
                found = finder.receive(bytes.fromhex(parts[3])) or found
            else:
                break
        item = finder.poll()
        if item:
            asked.append(item[1].hex())
            proc.stdin.write("R " + item[0].hex() + "\n"); proc.stdin.flush(); proc.stdout.readline()
        if found:
            break
    proc.stdin.close(); proc.wait()
    return found, back, asked, clock[0]


found, back, asked, seconds = ask()
old_image = open(os.path.join(fixture, "old.bin"), "rb").read()
check(found is not None and not back, "repeater does not answer the query of the computer directly")
if found:
    check(found["size"] == len(old_image) and found["hash"] == hashlib.sha256(old_image).digest()[:8], "reported firmware is wrong")
    check(found["board"] == hashlib.sha256(b"sim_board").digest()[:4] and found["tag"] == "1.0.0", "reported device type or firmware tag is wrong")
    check(found["node"] == 0 and found["loader"] == 0 and found["job"] == bytes(4), f"state in the hello is wrong: {found['node']} {found['loader']} {found['job']}")
    print(f"Hello of the repeater: firmware {found['tag']}, {found['size']} bytes, after {seconds:.0f} s")

found, back, asked, seconds = ask(bytes.fromhex("77010203"), bytes.fromhex("aabbccdd"), first=1e9)
check(found is not None and found["hops"] == 2 and back == ["ccddaabb"] and asked[:1] == ["aabbccdd"],
      f"hello over 2 hops wrong: {found and found['hops']}, return route {back}, outbound route {asked[:1]}")
if found:
    print(f"Hello over 2 hops after {seconds:.0f} s, return route {back[0]}")


def while_busy():
    clock = [0.0]
    provider = Provider(manifest, blocks, bytes.fromhex("a1b2c3d4"), lambda n: 1.0, budget_ppm=50000, offer_min=10.0, offer_max=120.0,
                        now=lambda: clock[0], rng=random.Random(4).random)
    provider.wants[bytes.fromhex("77010203")] = set(range(provider.pages))
    clock[0] = provider.offer_at - 1.0
    first = provider.poll()
    clock[0] = provider.offer_at + 1.0
    second = provider.poll()
    third = provider.poll()
    clock[0] = provider.offer_at + 1.0
    soon = provider.poll()
    clock[0] = provider.offered_at + 121.0
    late = provider.poll()
    finder = Finder(bytes.fromhex("a1b2c3d4"), bytes(8), lambda n: 1.0, Budget(50000, lambda: clock[0]), first=0.0, now=lambda: clock[0], rng=random.Random(5).random)
    clock[0] += 500.0
    before = finder.quiet()
    asked = finder.poll()
    return (first and first[2], second and second[2], third and third[2], soon and soon[2], late and late[2], provider.busy()), (before, asked and asked[0][2], finder.quiet())


order, quiet = while_busy()
check(order == (3, 1, 3, 3, 1, True), f"offers during a transfer are not limited to one per longest interval: {order}")
check(quiet[0] >= 499.0 and quiet[1] == 7 and quiet[2] == 0.0, f"time since the last query is not tracked: {quiet}")


def invited():
    clock = [0.0]
    provider = Provider(manifest, blocks, bytes.fromhex("a1b2c3d4"), lambda n: 1.0, budget_ppm=50000, offer_min=10.0, offer_max=120.0,
                        now=lambda: clock[0], rng=random.Random(4).random)
    provider.wants[bytes.fromhex("77010203")] = set(range(provider.pages))
    clock[0] = provider.offer_at + 1.0
    provider.poll()
    clock[0] += 5.0
    before = provider.poll()
    provider.invite()
    clock[0] += 2.0
    offer = provider.poll()
    after = provider.poll()
    return before and before[2], offer and offer[2], after and after[2]


kinds = invited()
check(kinds == (3, 1, 3), f"a repeater that joins during a transfer gets no offer: {kinds}")


def data_first():
    clock = [1000.0]
    budget = Budget(50000, lambda: clock[0])
    provider = Provider(manifest, blocks, bytes.fromhex("a1b2c3d4"), lambda n: 2000.0, offer_min=10.0, offer_max=120.0, budget=budget,
                        now=lambda: clock[0], rng=random.Random(4).random, target=bytes.fromhex("77010203"), hops=[bytes.fromhex("aabb")])
    finder = Finder(bytes.fromhex("a1b2c3d4"), bytes(8), lambda n: 100.0, budget, first=0.0, least=5.0, most=120.0, now=lambda: clock[0], rng=random.Random(5).random)
    finder.asked_at = clock[0]
    provider.wants[bytes.fromhex("77010203")] = {page for page in range(provider.pages) if blocks[page]}
    provider.offer_at = 0.0
    kinds = []
    for step in range(4000):
        clock[0] += 0.1
        packet = provider.poll()
        if packet is None and not kinds:
            asked = finder.poll()
            if asked:
                kinds.append(7)
        elif packet is not None:
            kinds.append(packet[2])
            break
    waited = finder.poll() is None
    clock[0] += 121.0
    provider.poll()
    return kinds, waited, finder.poll() is not None


kinds, waited, overdue = data_first()
check(kinds == [3] and waited, f"a query takes the airtime a waiting data packet needs: {kinds}")
check(overdue, "a query never gets through during a transfer")


def progress():
    clock = [0.0]
    provider = Provider(manifest, blocks, bytes.fromhex("a1b2c3d4"), lambda n: 100.0, budget_ppm=50000, offer_min=10.0, offer_max=120.0,
                        now=lambda: clock[0], rng=random.Random(4).random)
    provider.offer_at = 1e9
    peer = bytes.fromhex("77010203")
    provider.wants[peer] = {page for page in range(provider.pages) if blocks[page]}
    total, sent, steady, on_time, parts = provider.packets_total(), 0, True, True, 0
    first = provider.packets_left(peer)
    whole = provider.time_left(peer)
    started = clock[0]
    while provider.busy() and sent < 10000:
        left = provider.packets_left(peer)
        if provider.poll() is None:
            wait = provider.next_in()
            on_time = on_time and wait is not None and wait > 0.0
            clock[0] += (wait or 0.0) + 0.001
            on_time = on_time and provider.poll() is not None
        sent += 1
        steady = steady and provider.packets_left(peer) == left - 1
        now = provider.current()
        parts = max(parts, now[3] if now else 0)
    return first, total, sent, steady, on_time, parts, provider.next_in(), whole, clock[0] - started


first, total, sent, steady, on_time, parts, idle, whole, took = progress()
check(first == total and sent == total and steady, f"packet count does not match what is sent: {first} waiting, {total} expected, {sent} sent, steady {steady}")
check(on_time, "the next packet does not go out at the announced time")
check(parts > 1, "no page with several packets in the test package")
check(idle is None, "a waiting time is shown although nothing is waiting")
check(whole > 0.0 and abs(whole - took) < 5.0, f"remaining time {whole:.0f} s does not fit the {took:.0f} s the transfer took")


def spread_settings(name, routed):
    clock = [0.0]
    blob = open(os.path.join(fixture, name), "rb").read()
    settings = Settings(blob, bytes.fromhex("a1b2c3d4"), lambda n: 80 + n * 5.6, Budget(50000, lambda: clock[0]), least=10.0, most=120.0,
                        now=lambda: clock[0], rng=random.Random(6).random)
    proc = subprocess.Popen([binary, os.path.join(fixture, "old.bin"), os.path.join(fixture, "good.pub"), "sim_board", os.path.join(fixture, "slot_b.bin")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if routed:
        settings.note_at = 1e9
        settings.push("77010203", bytes.fromhex("aabbccdd"), 2)
    paths, state = [], None
    for step in range(9000):
        clock[0] += 0.1
        proc.stdin.write("T 100\n"); proc.stdin.flush()
        while True:
            line = proc.stdout.readline().strip()
            if line.startswith("S "):
                if not routed:
                    settings.receive(bytes.fromhex(line[2:]))
            elif not line.startswith("V "):
                break
        item = settings.poll()
        if item:
            paths.append(item[1].hex())
            proc.stdin.write("R " + item[0].hex() + "\n"); proc.stdin.flush(); proc.stdout.readline()
        if step % 50 == 49:
            proc.stdin.write("Q\n"); proc.stdin.flush()
            state = proc.stdout.readline().split()
            if state[8] == str(settings.revision):
                break
    proc.stdin.close(); proc.wait()
    return state, settings, paths, clock[0]


state, settings, paths, seconds = spread_settings("settings.bin", False)
check(state[8] == "5" and settings.asks >= 1 and all(p == "" for p in paths), f"settings do not reach a repeater in range: {state}")
print(f"Settings to a repeater in range: {settings.sent} packets, {settings.sent_ms / 1000:.1f} s airtime, after {seconds:.0f} s")
state, settings, paths, seconds = spread_settings("settings2.bin", True)
check(state[8] == "6" and settings.asks == 0 and paths and all(p == "aabbccdd" for p in paths), f"settings do not reach a repeater over a route: {state} {paths[:2]}")
print(f"Settings over 2 hops: {settings.sent} packets, {settings.sent_ms / 1000:.1f} s airtime")


def load_control():
    clock = [0.0]
    budget = Budget(5000, lambda: clock[0], most=50000)
    clock[0] += 300.0
    budget.take(1e9)
    deaf = budget.ppm
    budget.heard(10.0)
    clock[0] += 61.0
    budget.take(1e9)
    budget.ppm = 5000
    steps = []
    for _ in range(5):
        clock[0] += 61.0
        budget.take(1e9)
        steps.append(budget.ppm)
    budget.heard(1500.0)
    dropped = (budget.ppm, budget.ms <= 2000.0)
    for _ in range(4):
        budget.heard(500.0)
        clock[0] += 30.0
        budget.take(1e9)
    held = budget.ppm
    fixed = Budget(5000, lambda: clock[0])
    clock[0] += 600.0
    fixed.take(1e9)
    return steps, dropped, held, fixed.ppm, deaf


steps, dropped, held, plain, deaf = load_control()
check(deaf == 5000, "airtime of the computer rises although the companion reports no received packets")
check(steps == [10000, 20000, 40000, 50000, 50000], f"airtime of the computer does not rise on a quiet channel: {steps}")
check(dropped == (5000, True) and held == 5000, f"airtime of the computer does not fall back with traffic: {dropped} {held}")
check(plain == 5000, "airtime changes although no upper limit is set")


def busy_routed():
    clock = [0.0]
    budget = Budget(5000, lambda: clock[0], most=10000)
    sent = 0
    while clock[0] < 3600.0 and not sent:
        clock[0] += 30.0
        budget.heard(1600.0)
        sent += budget.take(3115.0)
    return sent, clock[0]


sent, after = busy_routed()
check(sent == 1 and after <= 700.0, f"a packet over one hop never goes out on a busy channel: sent {sent} after {after:.0f} s")


def both_queries():
    finder = Finder(bytes.fromhex("a1b2c3d4"), hashlib.sha256(open(os.path.join(fixture, "good.pub"), "rb").read()).digest()[:8],
                    lambda n: 1.0, Budget(50000, lambda: 0.0), now=lambda: 0.0, rng=random.Random(5).random)
    finder.ask_at = 0.0
    finder.route(bytes.fromhex("77010203"), bytes.fromhex("aabbccdd"), 2)
    finder.routes["77010203"]["ask_at"] = 1e9
    plain = finder.poll()[0]
    finder.ask_at = 1e9
    finder.routes["77010203"]["ask_at"] = 0.0
    routed = finder.poll()[0]
    proc = subprocess.Popen([binary, os.path.join(fixture, "old.bin"), os.path.join(fixture, "good.pub"), "sim_board", os.path.join(fixture, "slot_b.bin")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    replies = []
    for packet in (plain, routed):
        proc.stdin.write("R " + packet.hex() + "\n"); proc.stdin.flush(); proc.stdout.readline()
    for step in range(600):
        proc.stdin.write("T 100\n"); proc.stdin.flush()
        while True:
            line = proc.stdout.readline().strip()
            if line.startswith("S ") or line.startswith("V "):
                replies.append(line.split()[:3] if line.startswith("V ") else ["S"])
            else:
                break
        if replies:
            break
    proc.stdin.close(); proc.wait()
    return replies


pinger = Finder(bytes.fromhex("a1b2c3d4"), bytes(8), lambda n: 1.0, Budget(50000, lambda: 0.0), first=1e9, now=lambda: 0.0)
check(pinger.receive(b"L2\x04\x00" + bytes.fromhex("7701020311223344")) is None and len(pinger.pongs) == 1, "a ping is not noted")
answer = pinger.poll()
check(answer is not None and answer[0][2] == 5 and answer[0][4:] == bytes.fromhex("77010203a1b2c3d411223344") and answer[1] == b"",
      f"a ping is not answered with a pong: {answer}")
check(pinger.poll() is None, "a pong is sent twice")

two = Finder(bytes.fromhex("a1b2c3d4"), [bytes([1]) * 8, bytes([2]) * 8], lambda n: 1.0, Budget(50000, lambda: 0.0), first=0.0, now=lambda: 0.0)
first_query = two.poll()
check(first_query is not None and first_query[0][8:16] == bytes([1]) * 8 and two.ask_at <= 60.0, "the first query does not use the current key or the second key is not asked soon")

replies = both_queries()
check(replies[:1] == [["V", "2", "ccddaabb"]], f"targeted query after a general one is not answered over the return route (repeater with a weak power amplifier): {replies}")
found, back, asked, seconds = ask(bytes.fromhex("deadbeef"), bytes.fromhex("aabbccdd"), first=1e9)
check(found is None and not back and len(asked) > 0, "repeater answered a query addressed to another one")

check(abs(lora_airtime_ms(170, 8, 62500, 8) - 1590) < 5 and abs(lora_airtime_ms(170, 10, 250000, 5) - 833) < 5, f"airtime calculated wrongly: {lora_airtime_ms(170, 8, 62500, 8):.0f} ms")
def urgent_query():
    clock = [100.0]
    budget = Budget(5000, lambda: clock[0])
    finder = Finder(bytes.fromhex("a1b2c3d4"), bytes(8), lambda n: 200.0, budget, first=1e9, now=lambda: clock[0], rng=random.Random(5).random)
    finder.route(bytes.fromhex("a1c5cb4f"), bytes([0x76]), 1)
    finder.routes["a1c5cb4f"]["ask_at"] = 1e9
    budget.claim()
    plain = finder.poll()
    finder.refresh("a1c5cb4f", 0.0, False)
    automatic = finder.poll()
    finder.routes["a1c5cb4f"]["ask_at"] = 1e9
    route = finder.refresh("a1c5cb4f", 0.0)
    due = finder.due()
    budget.claim()
    asked = finder.poll()
    return plain, automatic, route is not None, due, asked, finder.due()


plain, automatic, known, due, asked, after = urgent_query()
check(plain is None and automatic is None, "a query pushes ahead of waiting update data")
check(known and due and asked is not None and asked[1] == bytes([0x76]) and not after, f"ask now does not go out over the route while update data waits: {asked}")
def unanswered_route():
    clock = [0.0]
    finder = Finder(bytes.fromhex("a1b2c3d4"), bytes(8), lambda n: 200.0, Budget(50000, lambda: clock[0]), first=1e9, now=lambda: clock[0], rng=lambda: 1.0)
    finder.route(bytes.fromhex("a1c5cb4f"), bytes([0x76]), 1)
    times = []
    while clock[0] < 4 * 3600:
        sent = finder.poll()
        if sent and sent[1]:
            times.append(clock[0])
        clock[0] += 10.0
    return times


times = unanswered_route()
check(len(times) >= 8 and all(b - a <= 1800.0 + 10 for a, b in zip(times[3:], times[4:])), f"queries over a route stop after unanswered ones: {times}")
print(f"Provider test: {failures} errors")
sys.exit(1 if failures else 0)
