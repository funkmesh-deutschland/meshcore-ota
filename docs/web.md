# Web interface and running as a service

`meshcore-ota` can show its state in a browser and run without an open console, for example on a Raspberry Pi next to the companion.

![Map with repeaters and the way of a package](images/web-map.png)

## Starting it

```
meshcore-ota web
```

does the same as `meshcore-ota update` (query, build, sign, send), prints plain lines instead of the dashboard and serves the web interface on port 8080. Open `http://localhost:8080/` on the same computer.

Without `--serial` or `--ble` the command uses the companion, the airtime and the test mode stored in `config.json` by menu item 6. If no companion is chosen yet, the web interface starts anyway and asks for it on the page "Setup". When the connection to the companion breaks, the program tries again every 30 seconds.

| Option | Effect |
| --- | --- |
| `--web [PORT]` | for `update`: also serve the web interface. For `web`: another port than 8080 |
| `--listen ADDRESS` | address to listen on. The default `127.0.0.1` only accepts the computer itself. `0.0.0.0` accepts other devices in the network |
| `--web-password PASSWORD` | the browser asks for this password. The user name does not matter |

Menu item 10 stores port, reach and password in `config.json`. The dashboard (menu item 1) then serves the web interface as well.

The connection is not encrypted and the password travels with every request. Open the interface to your own network only.

## What it shows

| Area | Contents |
| --- | --- |
| Companion | name, ID, radio parameters, firmware, and the settings package that is being distributed |
| Airtime | the share in use right now and its limits, the share actually used, how busy the channel is with other traffic, and the time until the next packet |
| Network | the map or the network diagram |
| Repeaters | the list of your repeaters and of all others that have reported |
| Offered updates | the packages on offer |
| Log | the latest events |

### Network

The map shows the computer and the repeaters at their positions. A dotted grey line is the route the computer uses to reach a repeater. A dashed orange line is a package on its way from one station to the next, with the progress next to it. Once everything is sent the line turns solid.

The colour of a repeater tells its state:

| Colour | State |
| --- | --- |
| teal | up to date |
| orange | loading, or carrying a package for others |
| blue | has the update completely, is applying it, or runs it on trial |
| red | rolled back, or the loader rejected the update |
| grey | no report, or not reachable |

Positions come from the location a repeater sends in its adverts, as far as the companion has it among its contacts. A position entered in the list takes precedence. Repeaters without a position are lined up at the bottom of the map.

"Show as network diagram" arranges the stations by their distance from the computer instead. This view needs no positions.

The map background is loaded by the browser from the servers of OpenStreetMap. The checkbox below the map switches it off. Without an internet connection the stations and lines are drawn on an empty background.

### Repeaters

![List of repeaters](images/web-repeaters.png)

| Column | Contents |
| --- | --- |
| Repeater | name, ID and device type |
| Firmware | the build the repeater last reported |
| State | what the repeater is doing, with progress, the page in transfer, the time until the next packet and the remaining time. Below that the airtime share the repeater uses, its settings revision, and the repeaters it serves |
| Path | the route from the computer, and the repeater it loads from if that is not the computer |
| Signal | signal strength of the last packet heard directly |
| Heard | time since the last report or request |

The states in the list:

| State | Meaning |
| --- | --- |
| loading | receives an update, from the computer or from another repeater |
| carrying | collects a package it does not need itself and hands it on |
| waiting | everything requested is sent, or the package is being built |
| complete | has the update completely. With automatic apply the time until then is shown |
| applying | is swapping the firmware |
| on trial | runs the new firmware and waits for an answer from a neighbour |
| up to date | runs the latest released build |
| rolled back, rejected | the update was undone or refused, see [concept.md](concept.md) |
| not reachable | did not answer. Its update is offered for repeaters that can carry it there |
| no report | entered in the list, nothing heard yet |

Buttons:

- **Edit** fills the form below the list with the entry. There you change the name and the position. "Pick the position on the map" takes the next click on the map as the position.
- **Add to my repeaters** does the same for a repeater that reported but is not in your list.
- **Remove** takes the repeater off the list.
- **Ask now** sends a query to this repeater without waiting for the next regular one. It goes out over the known route, even while update data waits for airtime. The log shows which way it takes.

A repeater can also be entered by hand with the first 8 hex characters of its key. For repeaters in your list the program looks for a route by itself, see [app.md](app.md).

## Setup

The page "Setup" offers everything the menu of the console offers:

| Area | What it does |
| --- | --- |
| Companion connection | port over USB or Bluetooth, airtime, upper limit, hops and test mode. Saving connects again with the new values |
| Release versions | switches each version on or off for sending. "Look for new versions" asks GitHub |
| Build firmware | builds a version for a device with your key and presets. The progress appears below. Files for the first installation can be downloaded directly, for example onto a phone for the DFU app |
| Settings and presets | create, change and delete presets. "Save presets" stores them and sends the new revision, "Send to the repeaters now" announces it again |
| My repeaters from the contacts | takes repeaters from the contacts of the companion into your list. "Ask all repeaters again" starts a new query |
| Command to a repeater | logs in with the admin password and sends commands such as `ota info` or `start ota`, like the command line of the MeshCore app. The password is not stored. After the login the program waits about six seconds until the channel is quiet, and it sends a command up to three times when no reply comes, the last time by flood. `reboot`, `clkreboot`, `shutdown`, `start ota` and `erase` are sent once only |
| Key | shows the key ID and the public key, offers `public.txt` for download and takes over a private key from a file. The private key is never offered for download |
| Custom firmware | firmware source and build flags per device, see [custom.md](custom.md) |
| Web interface | port, reach and password. They take effect at the next start |
| Program | looks for a new version and installs it, see [update.md](update.md) |

In the list of repeaters on the overview, "Find route" starts a path discovery through the companion, and "Route by hand" sets the hops to a repeater, for example `76` or `76,77`, or `direct`. The route is stored in `repeaters.json` and used again after a restart; `direct` removes it. "Command" opens the command form for this repeater.

On the map, stations without a position of their own are drawn between their neighbours with a dashed outline and move with the map. A hop of a route is matched to one of your repeaters first when several contacts share the same first byte of the key.

## Programming interface

The page reads its state from `/api/state` and sends changes as `POST` requests. They can be used by other programs. The most important ones:

| Request | Contents |
| --- | --- |
| `GET /api/state` | the complete state as JSON: `companion`, `airtime`, `settings`, `packages`, `repeaters`, `links`, `log` |
| `POST /api/repeater` | add or change an entry: `{"id": "4c9e21b8", "name": "Mast North", "lat": 50.58, "lon": 9.68}`. Without `lat` and `lon` the position is removed |
| `POST /api/remove` | `{"id": "4c9e21b8"}` |
| `POST /api/query` | `{"id": "4c9e21b8"}` |
| `GET /api/setup` | everything the page "Setup" shows: `config`, `ports`, `versions`, `builds`, `install`, `settings`, `contacts`, `key`, `custom`, `program` |
| `POST /api/release` | `{"version": "v1.19.0", "on": true}` |
| `POST /api/build` | `{"version": "v1.19.0", "device": "Xiao_nrf52_repeater", "test": false, "release": true}`, progress in `jobs` of the state |
| `POST /api/presets` | `{"presets": [{"name": "standard", "values": {"tx": "20"}}]}` |
| `POST /api/cli` | `{"id": "4c9e21b8", "password": "...", "commands": "ota info\nota peers"}` |
| `POST /api/route` | `{"id": "4c9e21b8", "hops": "76,77"}` |
| `POST /api/discover` | `{"id": "4c9e21b8"}` |
| `POST /api/link` | `{"kind": "serial", "port": "/dev/ttyACM0", "airtime": 0.5, "airtime_max": 5, "hops": 2, "test": false}` |
| `GET /files/install/<name>` | a file from the folder `install` |

`POST` requests need the header `Content-Type: application/json`.

## As a service on Linux

Example for systemd with the program in `/opt/meshcore-ota`. Choose the companion once with `./meshcore-ota` and menu item 6, then create `/etc/systemd/system/meshcore-ota.service`:

```
[Unit]
Description=MeshCore-OTA
After=network-online.target

[Service]
WorkingDirectory=/opt/meshcore-ota
ExecStart=/opt/meshcore-ota/meshcore-ota web --listen 0.0.0.0 --web-password change-me
Restart=on-failure
RestartSec=30
User=meshcore

[Install]
WantedBy=multi-user.target
```

```
sudo systemctl enable --now meshcore-ota
journalctl -u meshcore-ota -f
```

The user of the service needs access to the serial port of the companion (on most systems the group `dialout`) and write access to the folder. On a Raspberry Pi with a 64-bit system use `meshcore-ota-linux-arm64`.

Repeaters keep what they have loaded. After a restart of the service they continue where they left off.
