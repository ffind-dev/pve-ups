<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="Screenshots/logo/wordmark-on-dark.svg">
    <img src="Screenshots/logo/wordmark-on-light.svg" alt="PVE-UPS" width="300">
  </picture>
</p>

<p align="center">
  <b>UPS shutdown appliance for Proxmox VE.</b><br>
  Set up in the browser, no config files, no agents on the hosts.
</p>

<p align="center">
  <a href="#installation">Installation</a> ·
  <a href="#connecting-the-targets">Connecting the targets</a> ·
  <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="https://ffind-dev.github.io/pve-ups/manual.html">Manual</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="README.de.md">Deutsch</a>
</p>

![Overview during a power outage: UPS-A on battery, two targets about to shut down, the others keep running](Screenshots/overview-outage.png)

PVE-UPS watches one or more UPS devices and shuts your machines down in order when the
battery runs low. It replaces vendor-locked appliances such as APC PowerChute Network
Shutdown.

| | |
|---|---|
| **Reads the UPS via** | SNMP network card (RFC 1628, APC PowerNet, CyberPower), a NUT server, or apcupsd (Beta) |
| **Shuts down** | Proxmox VE, Proxmox Backup Server, and any other machine over SSH (Beta) |
| **Runs as** | an unprivileged LXC (about 256 MB RAM) or a Docker container |
| **Reports to** | webhooks (Teams, Slack, Discord, ntfy, custom), e-mail, REST/JSON |
| **Languages** | interface in English, German and Italian; manual in English and German |

> [!IMPORTANT]
> PVE-UPS belongs in an **internal management network**. It holds credentials that can power
> off servers: reachable from trusted networks only, never exposed to the internet.
> `/api/status` and `/api/health` are readable without a login on purpose, so monitoring can
> poll them.

## Installation

### On a Proxmox VE host (LXC)

Run in the node shell (web UI → node → `>_ Shell`, as root). The script downloads the latest
release and creates the container:

```bash
bash -c "$(curl -fsSL https://github.com/ffind-dev/pve-ups/releases/latest/download/install.sh)"
```

With options, for example a static address:

```bash
curl -fsSL https://github.com/ffind-dev/pve-ups/releases/latest/download/install.sh | bash -s -- \
  --ctid 950 --ip 10.0.0.50/24 --gateway 10.0.0.1 --hostname pve-usv
```

<details>
<summary><b>All options</b></summary>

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
| `--allow-ceph-storage` | off | Accept a Ceph-backed `--storage` |

The installer refuses Ceph-backed storage unless told otherwise: the container has to keep
running while the cluster it shuts down goes away, and once the pool loses `min_size` its own
disk stops answering.

</details>

PVE-UPS is also listed on [community-scripts.org](https://community-scripts.org/).

### With Docker

The image is multi-arch (`amd64`, `arm64`, `arm/v7`), so it also runs on a Raspberry Pi:

```bash
curl -fsSLO https://raw.githubusercontent.com/ffind-dev/pve-ups/main/docker-compose.example.yml
mv docker-compose.example.yml docker-compose.yml
docker compose up -d
```

<details>
<summary><b>What is different with Docker</b></summary>

- **Updates** come as a new image: `docker compose pull && docker compose up -d`. The
  configuration and the event log stay in the two named volumes.
- **Time and time zone** belong to the Docker host. Set `TZ` on the container, otherwise the
  self-test schedule runs in UTC.
- **If your network lies within `172.17.0.0/16` – `172.31.0.0/16`**, move Docker's address
  pool *before* the first start, or the container cannot reach devices in it. In
  `/etc/docker/daemon.json`:
  `{"bip":"10.210.0.1/24","default-address-pools":[{"base":"10.211.0.0/16","size":24}]}`,
  then `systemctl restart docker`.

Everything else works as in the LXC.

</details>

### First steps

1. Open **`http://<address>:8080`** and set a password.
2. Under **Settings**, add your UPS devices and targets. Every entry has a **Test** button.
3. If PVE-UPS runs on one of the targets, tick **PVE-UPS runs here** there: that target always
   goes last. In a cluster whose guests are stopped first, pick the container under
   **Triggers** instead, so it is never stopped itself.
4. Try it with the **Simulation**. While **Dry-run** is on, which is the default, nothing is
   ever shut down.
5. When everything fits, switch dry-run off under **Triggers**. The header then says **Armed**.

## Connecting the targets

| | Proxmox VE | Proxmox Backup Server | Any other machine |
|---|---|---|---|
| Type | Proxmox VE | Proxmox Backup Server | SSH (Beta) |
| Address | `https://<ip>:8006` | `https://<ip>:8007` | host and port |
| Credential | API token | API token | key pair or password |
| Privilege | `Sys.PowerMgmt` on `/nodes` | `Sys.PowerManagement` on `/system/status` | may run the shutdown command |

Give every target **its own address**. The shutdown goes to the machine behind it, and a node
that is already off cannot pass the command on for the others.

### Proxmox VE

Run once in a node shell, as root. In a cluster, once on any node is enough:

```bash
pveum user add ups@pve
pveum role add UpsShutdown -privs "Sys.PowerMgmt"
pveum acl modify /nodes -user ups@pve -role UpsShutdown
pveum user token add ups@pve shutdown --privsep 0
```

The last command prints the token ID (`ups@pve!shutdown`) and the secret, which is shown only
once. Leave **Verify TLS certificate** off as long as the host uses Proxmox's self-signed
certificate. The cluster options need further privileges; **Test** names the missing ones.

### Proxmox Backup Server

Run in the shell of the Backup Server. Both the user and the token need the entry, and only
the `Admin` role carries the privilege:

```bash
proxmox-backup-manager user create ups@pbs
proxmox-backup-manager user generate-token ups@pbs shutdown
proxmox-backup-manager acl update /system/status Admin --auth-id 'ups@pbs'
proxmox-backup-manager acl update /system/status Admin --auth-id 'ups@pbs!shutdown'
```

> [!WARNING]
> **Think twice before attaching a production Backup Server.** This is an `Admin` token, kept
> in the environment whose compromise the backups are meant to survive. Better: a separate
> PVE-UPS instance in its own management segment, or let the Backup Server ride out short
> outages on its own UPS.

### Any other machine over SSH

Linux of any distribution, a NAS, BSD, Windows with OpenSSH. PVE-UPS logs in and runs one
shutdown command, a preset or your own, optionally through `sudo`.

- **One key pair per target**, generated on the appliance. The page shows the line for
  `authorized_keys`, already restricted to the shutdown command.
- **The host key is pinned**: the first **Test** shows its fingerprint to confirm. Nothing is
  sent to a server whose key is unconfirmed or has changed.
- **The test never runs the command.** Check once by hand that the account may shut down, for
  example with `sudo -n -l systemctl poweroff`.

## When it shuts down

Every UPS is evaluated on its own. **One** condition is enough; an empty field switches it off,
and each UPS can have its own values:

| Condition | Default |
|---|---|
| On battery longer than | 600 s |
| Runtime below | 10 min |
| Charge below | 30 % |
| The UPS reports "battery low" | on |

A target with several UPS devices goes down when **all** of them are critical (AND, redundant
power supplies) or as soon as **one** is (OR). Targets in the same stage go at the same time,
the machine that runs PVE-UPS always last.

**Built to fail safe**

- **Losing contact with a UPS is an alarm, not an outage.** It never starts a shutdown on its
  own, unless you switch that on. A countdown that is already running continues.
- **Time on battery is measured by PVE-UPS**, not taken from the UPS, and survives a restart.
- **Targets cannot block each other**: every call has a hard deadline, and a failed shutdown is
  tried three times.
- **Ready again by itself** once every UPS has been back on mains for five minutes.
- **Dry-run is never silent**: the overview, the event log and `/api/health` say so while it is
  on.
- The service runs **unprivileged**, and secrets never leave the appliance through the API.

## Features

**See what happens**
- Overview with every UPS, every target and which UPS feeds it, live
- History of runtime, load, charge, power and input voltage, with outages and CSV export
- Simulation of an outage with the real shutdown logic; nothing is sent
- Replay of every recorded outage, with the reason for each decision

**Clusters** (Beta)
- Prepares a Proxmox VE cluster before its first node goes down: disarms the HA manager
  (Proxmox VE 9.2 or later) and, if you want, stops all guests first
- Hyper-converged clusters: guests first, then the Ceph maintenance flags
- Two rooms: if only one loses power, HA takes over in the other
- Every step is verified and limited in time; **Restore cluster** undoes it afterwards

**Know about it**
- Webhooks for Teams, Slack, Discord, ntfy, plain text, status JSON or your own template
- E-mail with STARTTLS or TLS; both with a severity filter and a test button
- A fixed code for every event, explained in the manual
- `/api/status` and `/api/health` for monitoring, without a login and without secrets

**Run it**
- A test for every UPS, target and channel, which names what is missing and which trigger the
  UPS cannot feed
- Scheduled self-test of all targets
- Optional: switch off the UPS output after the shutdown (NUT), so the machines start again
  when mains returns
- Export and import of the configuration, updates by upload

## Screenshots

| | |
|---|---|
| ![UPS details](Screenshots/ups-details.png)<br>**UPS details**: readings next to the trigger they are compared with | ![Simulation](Screenshots/simulation.png)<br>**Simulation**: what would happen, and why |
| ![History](Screenshots/history.png)<br>**History**: readings and outages over time | ![Replay](Screenshots/outage-replay.png)<br>**Replay**: a recorded outage, step by step |
| ![Targets](Screenshots/settings-targets.png)<br>**Targets**: who is fed by what, and the shutdown sequence | ![UPS settings](Screenshots/settings-ups.png)<br>**A UPS**: connection and its own thresholds |
| ![Cluster node](Screenshots/settings-cluster-node.png)<br>**A cluster node**: token, power supply, cluster options | ![SSH target](Screenshots/settings-ssh.png)<br>**A target over SSH**: restricted key, pinned host key |
| ![Triggers](Screenshots/settings-triggers.png)<br>**Triggers**: when to shut down | ![Webhook](Screenshots/settings-webhook.png)<br>**A webhook**: with its own template |

## Documentation

The manual is built in: the **?** in the header, in English and German, with a search and a
reference of all events. The one of the latest release is also
[online](https://ffind-dev.github.io/pve-ups/manual.html). It covers every setting, NAS systems as a NUT server, cluster
privileges, Ceph, two rooms and the UPS power-off.

![Manual: chapters on the left, content in the middle](Screenshots/manual.png)

## Updates

Download `pve-usv-<version>.tar.gz` from the
[releases page](https://github.com/ffind-dev/pve-ups/releases) and upload it under
**Settings → System**. The configuration is kept, and a copy of it is made before every update.
With Docker, pull the new image.

**No calling home:** PVE-UPS never contacts the internet to look for updates unless you ask for it.
**Check now** looks once for a newer release on GitHub; a daily check can be switched on and is off
by default. Both only show a link; with the daily check on, `/api/status` reports a new version too.

> [!NOTE]
> The product is called PVE-UPS, while the service and its paths are named `pve-usv`
> (`systemctl status pve-usv`, `/etc/pve-usv/config.yaml`, `/var/lib/pve-usv/`). That keeps
> existing installations compatible.

## Why not just NUT?

[NUT](https://networkupstools.org/) has excellent hardware support, but shutting down several
Proxmox hosts with it means config files and scripts on every one of them. PVE-UPS is one
appliance with an interface, and it uses NUT where NUT is strong: as a driver for USB and
serial devices. Thresholds and decisions stay in PVE-UPS, where you can see them.

## Limits

- Dependencies between cluster nodes and quorum are not managed; you set the order with stages.
- Proxmox Mail Gateway and Datacenter Manager have no integration of their own.
- Other vendor MIBs than APC and CyberPower are not supported; such a UPS needs RFC 1628 or a
  NUT driver. There is no direct USB or serial connection, only through NUT or apcupsd.
- NUT and apcupsd speak unencrypted. Use them inside a trusted network.

## Development

Python 3.11 or later. No hardware needed:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest --ignore=tests/ui

# browser tests of the interface
pip install -e ".[ui]" && playwright install chromium
pytest tests/ui

# start it with a simulated UPS
snmpsim-command-responder --data-dir=./snmpdata --agent-udpv4-endpoint=127.0.0.1:1161
PVE_USV_CONFIG=./dev-config.yaml PVE_USV_DB=./dev-events.db python -m app.main   # http://127.0.0.1:8080
```

<details>
<summary><b>Simulated UPS devices</b></summary>

| Source | Start | Connect to |
|---|---|---|
| SNMP, RFC 1628 | `snmpsim-command-responder` as above | port 1161, community `public` (mains) or `battery` (outage) |
| SNMP, APC only | same | community `apc` or `apc-battery` |
| SNMP, CyberPower only | same | community `cyberpower` or `cyberpower-battery` |
| NUT | `python -m tests.nutsim --port 3493 --scenario battery` | UPS name `ups`; scenarios `mains`, `battery`, `low`, `sparse` |
| apcupsd | `python -m tests.apcupsdsim --port 3551 --scenario battery` | scenarios `mains`, `battery`, `low`, `shutting`, `commlost`, `stale`, `legacy` |

</details>

## License

MIT, © 2026 Florian Finder. See [LICENSE](LICENSE).

<sub>Developed with AI assistance.</sub>
