# PVE-UPS

**GUI-based UPS shutdown appliance for Proxmox VE — a NUT alternative with a web wizard
and no config files.**

*Deutsche Fassung: [README.de.md](README.de.md)*

PVE-UPS monitors one or more UPS devices — **with an SNMP network card (standard RFC 1628
or a vendor MIB: APC PowerNet, CyberPower)** or **through a NUT server**, which is how USB and
serial UPS devices are read — and, on a power outage, shuts down one or more **Proxmox VE
hosts** (and, if you want, a **Proxmox Backup Server** or any other machine over **SSH**) in
an orderly fashion. The modern replacement for vendor-locked appliances such as APC
PowerChute Network Shutdown.
Everything is configured through a **web wizard**; monitoring is available as **REST/JSON**.

> [!IMPORTANT]
> PVE-UPS is built for an **internal (management) network**. It holds API tokens that can
> power off servers, so run it like any other management tool: reachable only from trusted
> networks, never exposed to the internet, behind the same firewalling and access control
> as the Proxmox web interfaces. Note that `/api/status` and `/api/health` are deliberately
> readable without a login so monitoring can poll them.

## Why not NUT?

[NUT](https://networkupstools.org/) has excellent hardware support, but for the common
"shut my Proxmox hosts down when the UPS runs low" case it means `upsd`/`upsmon` config
files and custom shutdown scripting on every host. PVE-UPS takes the appliance approach
instead — and where NUT hardware support is what you need, it uses NUT as a *driver*
rather than replacing it:

- **One LXC, one installer** — an unprivileged Debian container (~256 MB RAM) created by a
  single command on the PVE host.
- **No config files** — a web wizard with test buttons for every step; settings apply live.
- **No agents on the hosts** — shutdown goes through the Proxmox API using a dedicated,
  revocable **API token** with only the `Sys.PowerMgmt` privilege. No root SSH anywhere.
- **Vendor-neutral, but not naive about vendors** — the standard RFC 1628 UPS MIB via
  SNMP v1/v2c/v3 (pure-Python, no net-snmp), automatically switching to a vendor MIB where
  the standard falls short (APC PowerNet, CyberPower), or any existing NUT server as a
  client (read-only unless the optional UPS power-off is switched on).
- **NUT stays a driver, never the brain** — PVE-UPS reads variables from `upsd` (and, only
  if you switch on the optional UPS power-off, sends that one command). No `upsmon`, no
  `upssched`, no shutdown scripts: the thresholds, the host policy and the decision stay
  in the appliance, where you can see them.

## Screenshots

*Dashboard during a power outage — one UPS on battery, shutdown countdown running, with
the live power-feed diagram underneath:*

![Dashboard during a power outage](Screenshots/dashboard.png)

<details>
<summary>More screenshots (UPS status &amp; settings, shutdown targets, cluster preparation, simulation, outage replay, webhooks)</summary>

*UPS status cards — power source, the MIB actually in use, charge, remaining runtime:*

![UPS status](Screenshots/ups-status.png)

*A UPS entry: read via SNMP (network card), a NUT server or apcupsd, MIB selection, query
timeout and retries, optional per-UPS thresholds:*

![UPS settings](Screenshots/ups-settings.png)

*Shutdown targets — Proxmox VE, Backup Server or any machine over SSH per entry, which UPS
devices feed it, AND/OR logic, and the resulting feed diagram:*

![Shutdown targets](Screenshots/host-settings.png)

*Any machine over SSH (Beta): a key pair generated on the appliance, the line for
`authorized_keys` that restricts it to the shutdown command, and the pinned host key:*

![SSH shutdown target](Screenshots/host-settings-ssh.png)

*Live preview of the shutdown sequence: hosts sharing an order go at the same time, and
the appliance's own host is always last:*

![Shutdown sequence preview](Screenshots/shutdown-sequence-preview.png)

*Cluster options per host (Beta): shut the cluster down as a unit, disarm the HA manager,
and prepare a hyper-converged (Ceph) cluster:*

![Cluster options on a host](Screenshots/host-settings-cluster.png)

*Cluster preparation — the timeouts each step gets, the worst-case battery time they add
up to, and whether a failed preparation holds the shutdown back:*

![Cluster preparation settings](Screenshots/cluster-preparation.png)

*Simulate an outage: switch UPS devices on and off and watch, step by step, what the
real shutdown logic would do — nothing is sent anywhere:*

![Outage simulation](Screenshots/simulation.png)

*History: every outage of the period, and a recorded one replayed — the decisions as they
were taken, with the topology of that moment:*

![Outage replay in the history](Screenshots/history-replay.png)

*Webhooks: one per target, each with its own format (Slack, Discord, Teams, ntfy, status
JSON or a custom template), severity filter and test button:*

![Webhook settings](Screenshots/webhook-settings.png)

</details>

## Installation

Run in the **Proxmox node shell** (web UI → node → `>_ Shell`, as root). The script
downloads the latest release, unpacks it and creates the LXC:

```bash
bash -c "$(curl -fsSL https://github.com/ffind-dev/pve-ups/releases/latest/download/install.sh)"
# with options, e.g. a static IP:
curl -fsSL https://github.com/ffind-dev/pve-ups/releases/latest/download/install.sh | bash -s -- \
  --ctid 950 --ip 10.0.0.50/24 --gateway 10.0.0.1 --hostname pve-usv
```

All options are optional; `--help` lists them with their defaults
(`curl … | bash -s -- --help`):

| Option | Default | Meaning |
|---|---|---|
| `--ctid <id>` | `950` | ID of the new container |
| `--hostname <name>` | `pve-usv` | Hostname of the container |
| `--storage <name>` | automatic | Storage for the container disk (content `rootdir`). Without it: `local-lvm`, then `local-zfs`, then the first other non-Ceph storage |
| `--template-storage <name>` | `local` | Storage the Debian 12 template is downloaded to (content `vztmpl`). The default falls back to another suitable storage; a named one is refused if it cannot hold templates |
| `--bridge <bridge>` | `vmbr0` | Network bridge |
| `--ip <dhcp\|address/cidr>` | `dhcp` | `dhcp` or a static address such as `10.0.0.50/24` |
| `--gateway <ip>` | – | Default gateway, only used with a static `--ip` |
| `--memory <MB>` | `256` | RAM of the container |
| `--disk <GB>` | `4` | Size of the container disk |
| `--allow-ceph-storage` | off | Accept a Ceph-backed `--storage` (see below) |

On a **Ceph cluster** the installer refuses a Ceph-backed rootfs storage (and skips one
when picking automatically): this container has to keep running while the cluster it is
shutting down goes away, which on Ceph it cannot — once the pool loses `min_size` its own
disk stops answering. Pick a local storage, or override with `--allow-ceph-storage`.

PVE-UPS is also listed on [community-scripts.org](https://community-scripts.org/) (search
for "PVE-UPS") — a community-maintained collection of Proxmox helper scripts. The one-liner
above stays the reference path.

Then open the web UI at **`http://<container-ip>:8080`**:
1. Set the UI password.
2. Walk through the wizard (UPS devices → hosts → thresholds → optional webhook).
3. While **dry-run** is active nothing is shut down — ideal for testing.
4. When everything checks out: **disable dry-run** (mode "ARMED").

> The LXC typically runs on one of the protected hosts. Mark that host as **"This host"**
> in the host list — it is then guaranteed to shut down last. With the cluster-wide guest
> stop (or on a Ceph cluster), pick this container under *Triggers → This appliance*
> instead: the mark then follows that selection, and the guest stop knows which guest it
> must never stop.

## Docker (alternative deployment)

Prefer not to run an LXC? A prebuilt image is published on every release to
[`ghcr.io/ffind-dev/pve-ups`](https://github.com/ffind-dev/pve-ups/pkgs/container/pve-ups).
It is multi-arch — `linux/amd64`, `linux/arm64` and `linux/arm/v7` — so it also runs on a
Raspberry Pi 3/4/5 with either a 64-bit or a 32-bit OS; Docker picks the right variant:

```bash
curl -fsSLO https://raw.githubusercontent.com/ffind-dev/pve-ups/main/docker-compose.example.yml
mv docker-compose.example.yml docker-compose.yml
docker compose up -d
```

This mounts two named volumes (`/etc/pve-usv` for the config, `/var/lib/pve-usv` for the
event log, history and state) so data survives container recreation. Open
`http://<container-host>:8080` and run through the wizard as usual.

**Docker mode has two differences from the LXC deployment**, because there is no
privileged companion process (no systemd) inside the image:
- **No in-app updates.** The "Upload update package" button is hidden; update by
  pulling a new image tag and recreating the container
  (`docker compose pull && docker compose up -d`). Config and event log persist in the
  volumes.
- **No NTP/timezone management from the wizard.** Time and timezone are the
  Docker host's/orchestrator's responsibility — **set `TZ` on the container** (the example
  Compose file does). The self-test schedule runs in the container's local time, and
  without `TZ` the container runs in UTC.

> **If your network lies within `172.17.0.0/16` – `172.31.0.0/16`**, move Docker's default
> address pool *before* starting the container — Docker claims that range for its bridges,
> and the container would no longer reach a UPS or shutdown target in it. In
> `/etc/docker/daemon.json`:
> `{"bip":"10.210.0.1/24","default-address-pools":[{"base":"10.211.0.0/16","size":24}]}`,
> then `systemctl restart docker`.

Everything else (SNMP polling, Proxmox shutdown, thresholds, webhook, self-test) works
identically to the LXC deployment. The LXC install (above) remains the primary, fully
self-updating path.

## Connecting the hosts (API token)

The appliance shuts hosts down through the Proxmox API — no root SSH, no agent on the
host. Each host entry has a **type**, because Proxmox VE and Proxmox Backup Server use
different token schemes and privilege names:

| | Proxmox VE | Proxmox Backup Server |
|---|---|---|
| API port | 8006 | 8007 |
| Privilege | `Sys.PowerMgmt` | `Sys.PowerManagement` |
| Granted on | `/nodes` | `/system/status` |
| "Node" field | a label; must match a node name | a free label (PBS ignores it) |
| API URL | one per node — it decides which machine is shut down | one per server |

Picking the wrong type is the most common cause of a failing test: a Backup Server entered
as "Proxmox VE" rejects the request outright and reports *"Authentication failed (token
invalid?)"*, however valid the token is.

**Give every host entry its own API URL.** The shutdown is sent to the node behind the URL
you entered, so that is what decides which machine goes down — and a node that is already
powered off cannot forward the shutdown for the ones still to come. The "Node" name is
checked against the API and labels the host everywhere in the UI, but it no longer steers
the shutdown. Two entries sharing one URL are the exception, and PVE-UPS warns about it.

### Proxmox VE

It needs a dedicated user with a **single privilege** (`Sys.PowerMgmt`) and an API
token. Run **once** in a node shell (as root):

```bash
# 1) dedicated user (PVE realm)
pveum user add ups@pve

# 2) role that carries only the power-management privilege
pveum role add UpsShutdown -privs "Sys.PowerMgmt"

# 3) grant the role on /nodes (or narrower: /nodes/<name>)
pveum acl modify /nodes -user ups@pve -role UpsShutdown

# 4) create the API token — privilege separation OFF, so the token inherits the privilege
pveum user token add ups@pve shutdown --privsep 0
```

The last command prints the **token ID** (`ups@pve!shutdown`) and the **secret** (a UUID,
shown only this once — copy it now). Enter both in the wizard under **Shutdown targets**
(API URL is `https://<host-ip>:8006`) and check the connection with **Test**.

- **In a cluster, run the commands only once, on any node.** Users, API tokens and ACLs
  live at datacenter level (`/etc/pve`) and are therefore valid on every node — enter the
  *same* token ID and secret for each node you add. On standalone hosts that share no
  cluster, repeat the commands per host.
- Give every host entry **its own API URL** (`https://<this-node-ip>:8006`). The API would
  proxy a request to another node, but a node that has already been shut down cannot proxy
  for the ones still to come.
- Leave **Verify TLS** off as long as the host uses Proxmox's self-signed certificate.
- The token is revocable at any time: `pveum user token remove ups@pve shutdown`.

### Proxmox Backup Server

Run this in the shell of the Backup Server. The ACL is granted **twice** — once to the
user, once to the token:

```bash
proxmox-backup-manager user create ups@pbs
proxmox-backup-manager user generate-token ups@pbs shutdown
proxmox-backup-manager acl update /system/status Admin --auth-id 'ups@pbs'
proxmox-backup-manager acl update /system/status Admin --auth-id 'ups@pbs!shutdown'
```

Enter the API URL as `https://<pbs-ip>:8007` and check with **Test**. Three things differ
from Proxmox VE and explain the commands above:

- **Both ACL entries are required.** A token's permissions are computed from its own ACL
  entries and then intersected with those of its user, so a token can never exceed its
  user. Granting only one leaves the token without the privilege.
- **The role is `Admin`.** PBS has no fine-grained power-management role —
  `Sys.PowerManagement` is only carried by `Admin`. Granting it on `/system/status` rather
  than `/` keeps the scope as narrow as PBS allows.
- **The "Node" field is only a label.** PBS ignores the node in the API path, so the
  shutdown always addresses `/nodes/localhost/status`; nothing has to match the hostname.

> [!WARNING]
> **Consider carefully whether to attach a Backup Server here at all.** The token above is
> an `Admin` token, and PVE-UPS has to reach the PBS API from the very environment it
> protects. That widens the path from a compromised virtualisation host to the backups —
> which are exactly what should survive such a compromise. For production environments we
> **recommend against** attaching PBS to the same PVE-UPS instance that manages the PVE
> hosts. Alternatives: give the Backup Server its own shutdown path (a separate PVE-UPS
> instance, reachable only from a separate management segment), or let it ride out short
> outages on its own UPS runtime.

### Any other machine (SSH, Beta)

For everything that is not Proxmox — Linux of any distribution, a NAS, BSD, Windows with
OpenSSH — choose the type **SSH**. The appliance logs in and runs one shutdown command: a
preset (`systemctl poweroff`, `poweroff`, `shutdown -h now`, `shutdown /s /t 0`) or your
own, optionally through `sudo` (without a password, or with one sent on stdin).

- **One key pair per host**, generated on the appliance; the private key never leaves it.
  The card shows the line for `authorized_keys`, already restricted to the shutdown
  command (`restrict,command="…"`), so the key can do nothing else. Password login works
  too.
- **The server's host key is pinned**: the first **Test** shows its fingerprint to
  confirm. Nothing is sent to a server with an unconfirmed or changed key.
- **The test never runs the command** — it checks the host key and the login only. Verify
  once by hand that the account may shut down (e.g. `sudo -n -l systemctl poweroff`).

Details and a step-by-step example are in the manual (section 4).

## Features

- **Multiple UPS devices** per instance with host↔UPS mapping and per-host logic
  (**AND** = redundant power supplies, **OR** = split load), including a live feed diagram.
- **Three target types**, mixable in one instance: **Proxmox VE** nodes and a **Proxmox
  Backup Server** — each with its own token scheme and privilege check (but see the
  warning above before attaching a PBS in production) — and, as a Beta, **any machine over
  SSH** with a preset or custom shutdown command, a key pair per host and a pinned host
  key.
- **Two UPS sources**, freely mixable in one instance:
  - **SNMP v1/v2c and v3** (authPriv), read-only. Reads the standard RFC 1628 UPS MIB or a
    **vendor MIB** — currently **APC PowerNet**, which is what makes APC cards work that
    implement RFC 1628 partially (NMC2 below firmware sumx/sy v5.1.7) or not at all (NMC1:
    AP9617/AP9618/AP9619), and **CyberPower** (CPS-MIB, RMCARD family), read one value per
    request for cards that do not answer a request for several values at once. Picked
    automatically per UPS; selectable by hand.
  - **NUT server** (TCP 3493) as a client — for UPS devices without a network
    card. Works with the UPS server built into a Synology/QNAP/TrueNAS NAS, a Raspberry
    Pi, OPNsense, or a NUT install on a Proxmox host. QNAP and Synology prescribe their own
    values (QNAP: UPS name `qnapups`, user `admin`, password `123456`; Synology: UPS name
    and user `ups`, no password) and only answer hosts on their permitted-devices list —
    see the manual, section 5.
  - **apcupsd** (TCP 3551, **Beta**) — reads an existing apcupsd (Unraid, pfSense,
    OPNsense, a server with an APC on USB) through its network information server, without
    replacing it. Needs `NETSERVER on` and a `NISIP` that covers the appliance. Read-only;
    apcupsd's own shutdown (`SHUTTING DOWN`) counts as a low battery here. Where the choice
    is free, NUT remains the recommended way.
- **Web wizard** for UPS devices, hosts, thresholds and notifications — with test buttons;
  the UPS test breaks its result down per object, so a missing OID or NUT variable, wrong
  credentials and a blocked port are told apart at a glance. It also names the trigger
  conditions the device cannot feed at all, so no threshold is left silently dead.
- **Multilingual UI**: English (default), German and Italian, picked automatically from
  the browser language; user manual built in (English and German — the Italian UI links
  to the English one).
- Per-UPS **threshold overrides** on top of the global defaults.
- **History tab**: remaining runtime, load, charge, power and (NUT) input voltage of every UPS over time (1 hour to
  90 days, or any start and end you pick), with outages, triggers and unreachable stretches as coloured bands, event-log
  markers, drag-to-zoom, an outage table and CSV export. Kept for a configurable number of
  days in its own small database and written in the background, so it never touches the
  shutdown path; can be switched off. On for new installations, off after an update until
  switched on.
- **Proxmox VE cluster preparation** (**Beta**, needs Proxmox VE **9.2+**): once per
  cluster, before its first node goes down, the HA manager is disarmed, so services are not
  recovered onto nodes that are shutting down themselves. Verified rather than assumed, under
  a hard timeout, and a **“Restore cluster”** button undoes it afterwards. Because that
  preparation is cluster-wide while the shutdown is per host, **“shut the whole cluster down
  as a unit”** (on by default) takes every node of the cluster down as soon as one of them is
  due — otherwise a single failing UPS leaves the cluster in halves. Optionally, **every
  guest in the cluster is asked to shut down at once** before the first node goes down
  (“Stop all guests cluster-wide first”, off by default): faster than each node working
  through its guests in reverse startup order when the battery is short, at the price of
  ignoring that order. Marked Beta while it
  gathers field experience; opt-in throughout, and reports are welcome via
  [issues](https://github.com/ffind-dev/pve-ups/issues).
- **Hyper-converged clusters (Ceph)** (**Beta**): with the Ceph option on, PVE-UPS follows
  the official Proxmox order — disarm HA, then **stop every guest in the cluster**, then set
  the maintenance flags (`noout,nobackfill,norecover,norebalance`). Stopping the guests first
  is what makes such a cluster survivable: node by node the pool falls below `min_size` while
  guests are still running, their IO blocks and the last node never powers off. **Off by
  default** and skipped entirely on clusters without Ceph. It needs three more privileges,
  the appliance's own guest is picked from a list so it is never stopped, and that guest must
  not live on Ceph storage — the installer refuses that. Leave “as a unit” on here: a half
  shut-down hyper-converged cluster loses its monitor quorum and has no working storage.
- **Clusters across two rooms** (**Beta**): give each node its room as a **site**. If one
  room loses power, only its nodes go down and HA takes over in the other room; only when
  no complete room is left is the cluster prepared and shut down as a whole. Needs a quorum
  vote at a third location and PVE-UPS running outside the cluster (the Docker image fits
  there) — see the manual, section “Clusters across two rooms”. A partial outage is only
  allowed while the nodes left running keep corosync quorum and the Ceph monitor majority;
  otherwise the rest goes down prepared instead of being fenced.
- **Simulate an outage** with the real shutdown logic: a sandboxed copy of the engine runs
  your configuration on a simulated clock. Switch each UPS between mains, on battery,
  battery low and unreachable at any moment and watch the power-feed diagram, the events the
  appliance would write, and why each host goes down or stays up. Nothing is sent to any
  host.
- **Replay of real outages**: every outage is recorded (topology at its start, every event
  and state change) and can be played back from the History tab, with real timings, or
  exported as JSON for a support question.
- **Webhook notifications** on notable events — as many targets as you like, each with its
  own format (full status JSON, **Microsoft Teams**, **Slack**, **Discord**, **ntfy**,
  plain text, or a **custom template** with placeholder substitution), severity filter, a
  switch to mute configuration hints from the self-test,
  optional authentication header plus any extra headers the target needs (Nextcloud Talk
  and the like), and a test-send button. Sends run in parallel and under a
  common ceiling, so one unreachable target costs neither the others their notification
  nor the shutdown its battery. A target that stops working is reported like a broken
  shutdown credential: an event, a note on its card and a line on the dashboard — an
  alarm nobody receives is one nobody acts on.
- **E-mail notifications** as a target of their own (STARTTLS/TLS, login, several
  recipients, the same filter as the webhooks) — queued and sent in the background, so an
  unreachable mail server never costs battery time.
- **Fixed event codes** on every event and notification (e.g. 1001 “on battery”, 2001
  “shutdown sent”), each explained in the manual's event reference — filterable in the
  event log, and available to webhook receivers as `event_code`.
- **REST status** (`/api/status`, `/api/health`) — read-only, no auth, no secrets;
  event log of the last 48 h included. `/api/health` also counts how many shutdown targets
  passed their last self-test, how many notification targets are delivering, and whether
  dry-run is still on — all three are monitoring information and never change the reported
  status or the HTTP code. Event/webhook texts are uniformly English.
- **Config export/import**, NTP/timezone setup, scheduled connectivity self-test per target
  (start time plus an interval from 15 min to 24 h; the result is kept per host and shown
  on the dashboard), in-place **updates via package upload** in the web UI.

## Safety model

- **Fail-safe by default:** losing contact with the UPS is *not* a confirmed power outage —
  it raises an alarm and never shuts anything down. The same holds for a NUT server that
  answers with stale data because its driver died: that counts as unreachable, never as
  "on mains". Two explicit opt-ins refine this:
  continuing a confirmed on-battery countdown through a connection loss (default on),
  and treating a prolonged pure communication loss as an outage (default off) — that
  second one fires on silence only, so a device that answers with something unusable is an
  alarm but never a communication loss.
- **Dry-run by default:** after installation the engine only logs what it would do.
  A **test shutdown** simulates the shutdown order without any effect. Because that is the
  quietest failure there is — fully configured, self-test green, and nothing ever shuts
  down — the dashboard, the event log and `/api/health` all say so while it is on.
- **The outage is timed on this appliance's own clock**, never on the counter the UPS
  reports: RFC 1628 leaves that value undefined while on mains, and cards that keep the
  last transfer's figure used to fire the shutdown in the first second of an outage.
- **A failed shutdown is retried** (three attempts) instead of costing the machine: a 503
  from a busy `pveproxy` or an expired deadline is not proof that the node is going down.
- A confirmed trigger and the on-battery countdown are **persisted to disk** and survive
  a service restart. Nothing read back from that file may act on its own, though — it
  waits for one poll of the new process to confirm the outage is still running.
- **Ready for the next outage on its own:** a shutdown that was really sent stays latched,
  so a machine on its way down is never commanded twice. The latch is released once every
  UPS has been reachable and on mains for five minutes (configurable, or off for the
  manual "Reset state" button only) — a grid that dips twice in a minute must not re-arm in
  between, and an unreachable UPS never counts as mains being back.
- **"Own host last":** the host carrying the appliance is always shut down last.
- **Targets cannot block each other:** hosts sharing a shutdown order are commanded at the
  same time, each call has a hard deadline, and the appliance's own host still forms the
  final stage — so one machine that stops responding cannot delay the others or the
  battery countdown.
- The app runs **unprivileged**; a slim privileged companion applies updates and
  NTP/timezone changes. Secrets never leave the appliance via the API.

## UPS power-off (NUT, optional)

Off by default, per UPS, in the NUT part of the UPS form. When on, PVE-UPS tells the UPS to
switch its output off once the hosts it feeds are down, so the UPS can power them on again
when mains returns (with the BIOS set to power on after AC loss).

- **When:** while `this_host` is part of the outage, every UPS waits for it and goes right
  after its shutdown was accepted (before that event's notifications), never before;
  otherwise after the last stage. Only when every enabled host that UPS feeds (empty
  `ups_ids` = every UPS) accepted its shutdown. A fed host that runs on another feed
  (`ups_policy: all`, not due) is "not yet": the UPS waits, and goes once that host is
  down too. A fed host that is still being shut down or retried makes it wait as well;
  one that was given up on (every attempt failed) and is still running means nothing is
  sent and a critical event says why; one still on another feed when `this_host` leaves gets a
  warning. If the outage ends without a decision (`this_host`, which it feeds, could not
  be shut down, or mains returned while some hosts were already off), an event says so. A
  UPS that does not feed a failed `this_host` goes the way it would without one. At most
  once per UPS and outage; bounded to a few seconds. A UPS that feeds no enabled host is
  never powered off; the self-test points that out.
- **What:** `shutdown.return` (off after the delay, back on with mains). The delay is an
  explicit setting: PVE-UPS sets `ups.delay.shutdown`, reads it back, and sends nothing if
  the driver keeps a shorter value. The result is verified with upsd's command tracking
  where available, otherwise with `ups.timer.shutdown`. `load.off*` and `shutdown.stayoff`
  are never sent: they leave the output off. `driver.killpower` is not offered either:
  usbhid-ups may fall back to `load.off.delay` with its own short delay.
- **Mains back before the cut:** if PVE-UPS is still running (the UPS does not feed
  `this_host`), it sends `shutdown.reboot` so the output comes back whatever mains does —
  but only once mains has held for 30 s (and at least 3 polls), and only with at least
  15 s left before the cut. Otherwise it leaves the cut alone: `shutdown.return` brings
  the output back with mains. It never
  cancels the cut with `shutdown.stop`: the hosts are already off and would stay off. If
  mains drops again before the cycle's cut, it sends `shutdown.return` again, so the
  output does not come back on battery.
  **With `this_host`, PVE-UPS is gone by then, so the UPS's own behaviour decides** — some
  units cut the output and come back on mains by themselves, others stay off.
- **Dry-run, "Simulate shutdown" and the outage simulation never send anything**; they log
  "would send …".
- **Test button:** "Check UPS commands" shows `LIST CMD`. The test is offered only if the
  UPS lists `shutdown.return` and `shutdown.stop` and the driver publishes
  `ups.timer.shutdown`: it starts a 300 s countdown, checks that it runs and stops it again
  (retried), after a confirmation, and logs the result. Not available during an outage.
- **upsd user:** use a dedicated one with only the commands it needs, not `all`:

  ```
  [pveups]
      password = change-me
      instcmds = shutdown.return
      instcmds = shutdown.reboot
      instcmds = shutdown.stop
      # only if ups.delay.shutdown is not already set in ups.conf:
      actions = SET
  ```

  `shutdown.return` does the power-off, `shutdown.reboot` covers mains returning before
  the cut, and `shutdown.stop` is only needed for the test.

## Default triggers

**One** matching condition is enough (all editable in the wizard; empty field = off):

| Condition | Default |
|---|---|
| On battery longer than | 600 s |
| Runtime below | 10 min |
| Charge below | 30 % |
| UPS reports `battery low/depleted` | on |

Poll interval: 30 s on mains, 8 s on battery.

## Updates

Download the release asset (`pve-usv-<version>.tar.gz`) from the
[releases page](https://github.com/ffind-dev/pve-ups/releases) and upload it in the web UI
under **Update**. The configuration is preserved; the service restarts automatically.
Updating from 2.x works the same way (see the manual for the two behaviour changes).
Running in Docker instead? See [Docker](#docker-alternative-deployment) above —
updates there work by pulling a new image tag.

> **Note:** the product name is PVE-UPS, but service and paths are technically named
> `pve-usv` (`systemctl status pve-usv`, `/etc/pve-usv/config.yaml`,
> `/var/lib/pve-usv/`). This is intentional and keeps existing installations compatible.

## Developing / testing without hardware

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                       # unit tests, no hardware needed

# simulate an SNMP UPS (separate terminal); snapshots in ./snmpdata/:
snmpsim-command-responder --data-dir=./snmpdata --agent-udpv4-endpoint=127.0.0.1:1161

# ... or simulate a NUT server:
python -m tests.nutsim --port 3493 --scenario battery   # mains | battery | low | sparse

# ... or an apcupsd network information server:
python -m tests.apcupsdsim --port 3551 --scenario battery   # mains | battery | low | shutting | commlost | stale | legacy

PVE_USV_CONFIG=./dev-config.yaml PVE_USV_DB=./dev-events.db python -m app.main
# UI: http://127.0.0.1:8080
#   SNMP: host 127.0.0.1, port 1161, community "public"  -> mains (100 %)
#                                    community "battery" -> outage -> triggers fire
#         The APC snapshots carry PowerNet OIDs only, i.e. a card without RFC 1628:
#                                    community "apc"         -> mains, MIB resolves to APC
#                                    community "apc-battery"  -> outage on the APC MIB
#         Same for CyberPower (CPS-MIB only, read one object per request):
#                                    community "cyberpower"         -> mains, MIB resolves to CyberPower
#                                    community "cyberpower-battery" -> outage on the CyberPower MIB
#   NUT:  host 127.0.0.1, port 3493, UPS name "ups"
#   apcupsd: host 127.0.0.1, port 3551
```

## Limits / assumptions

- Hosts are shut down **individually**, each through its own API. For a **Proxmox VE
  cluster** the shutdown can be prepared once per cluster beforehand (HA disarm, the
  cluster-wide guest shutdown and the Ceph maintenance flags, see the feature list); beyond
  that PVE-UPS does not resolve dependencies between nodes and does not manage quorum. Node
  order stays manual — a MON node that should go last is reported, never re-sorted — and the
  guests are stopped in parallel rather than in their `startup` order. The preparation starts
  as soon as the *first* node of a cluster is due, which is why “shut the whole cluster down
  as a unit” exists: it is what keeps the shutdown and the preparation talking about the same
  set of machines — unless the nodes carry **sites** (4.4.0), where a single room is shut
  down without it and the preparation waits for the last room. That preparation is **Beta**
  in 4.0.0: the mechanism verifies every step and defaults to the safe choices, but it has
  seen few real clusters so far.
- Shutdown targets are **Proxmox VE and Proxmox Backup Server**. Proxmox Mail Gateway and
  Datacenter Manager are not implemented: each speaks its own token scheme, and shipping
  untested support would be worse than none.
- Reads the standard RFC 1628 UPS MIB, the APC PowerNet and CyberPower MIBs, a NUT
  server's variables, or the status report of an existing apcupsd (Beta).
  Other vendor MIBs are not implemented yet — a device outside those needs either RFC 1628
  or a NUT driver. There is no direct USB/serial support in the appliance itself; a locally
  attached UPS is reached through a NUT server.
- The NUT protocol is unencrypted. Use it inside a trusted network, or point it at an
  `upsd` listening on the loopback interface of the same machine. The same goes for
  apcupsd's network information server.
- In the optional Docker deployment, in-app updates and NTP/timezone management are not
  available (see [Docker](#docker-alternative-deployment)) — everything else is identical.

## License

MIT — Copyright © 2026 Florian Finder. See [LICENSE](LICENSE).

<sub>Developed with AI assistance.</sub>
