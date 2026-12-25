<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="Screenshots/logo/wordmark-on-dark.svg">
    <img src="Screenshots/logo/wordmark-on-light.svg" alt="PVE-UPS" width="300">
  </picture>
</p>

<p align="center">
  <b>USV-Shutdown-Appliance für Proxmox VE.</b><br>
  Einrichtung im Browser, ohne Konfigurationsdateien, ohne Agenten auf den Hosts.
</p>

<p align="center">
  <a href="#installation">Installation</a> ·
  <a href="#ziele-anbinden">Ziele anbinden</a> ·
  <a href="#funktionen">Funktionen</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="https://ffind-dev.github.io/pve-ups/handbuch.html">Handbuch</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="README.md">English</a>
</p>

![Übersicht während eines Stromausfalls: UPS-A auf Akku, zwei Ziele kurz vor dem Shutdown, die übrigen laufen weiter](Screenshots/overview-outage.png)

PVE-UPS überwacht eine oder mehrere USVs und fährt die Maschinen geordnet herunter, wenn der
Akku zur Neige geht. Es ersetzt herstellergebundene Appliances wie APC PowerChute Network
Shutdown.

| | |
|---|---|
| **Liest die USV über** | SNMP-Netzwerkkarte (RFC 1628, APC PowerNet, CyberPower), einen NUT-Server oder apcupsd (Beta) |
| **Fährt herunter** | Proxmox VE, Proxmox Backup Server und jede andere Maschine per SSH (Beta) |
| **Läuft als** | unprivilegierter LXC (rund 256 MB RAM) oder Docker-Container |
| **Benachrichtigt über** | Webhooks (Teams, Slack, Discord, ntfy, eigene), E-Mail, REST/JSON |
| **Sprachen** | Oberfläche in Englisch, Deutsch und Italienisch, Handbuch in Englisch und Deutsch |

> [!IMPORTANT]
> PVE-UPS gehört in ein **internes Management-Netz**. Es verwahrt Zugangsdaten, mit denen sich
> Server ausschalten lassen: nur aus vertrauenswürdigen Netzen erreichbar, nie aus dem
> Internet. `/api/status` und `/api/health` sind bewusst ohne Anmeldung lesbar, damit ein
> Monitoring sie abfragen kann.

## Installation

### Auf einem Proxmox-VE-Host (LXC)

In der Node-Shell ausführen (Weboberfläche → Node → `>_ Shell`, als root). Das Skript lädt das
aktuelle Release und legt den Container an:

```bash
bash -c "$(curl -fsSL https://github.com/ffind-dev/pve-ups/releases/latest/download/install.sh)"
```

Mit Optionen, etwa einer festen Adresse:

```bash
curl -fsSL https://github.com/ffind-dev/pve-ups/releases/latest/download/install.sh | bash -s -- \
  --ctid 950 --ip 10.0.0.50/24 --gateway 10.0.0.1 --hostname pve-usv
```

<details>
<summary><b>Alle Optionen</b></summary>

| Option | Standard | Bedeutung |
|---|---|---|
| `--ctid <id>` | `950` | ID des neuen Containers |
| `--hostname <name>` | `pve-usv` | Hostname des Containers |
| `--storage <name>` | automatisch | Storage für die Container-Platte (Inhalt `rootdir`). Ohne Angabe: `local-lvm`, dann `local-zfs`, dann der erste andere Nicht-Ceph-Storage |
| `--template-storage <name>` | `local` | Storage, auf den das Debian-12-Template geladen wird (Inhalt `vztmpl`). Der Standard weicht auf einen anderen geeigneten Storage aus; ein genannter wird abgelehnt, wenn er keine Templates aufnehmen kann |
| `--bridge <bridge>` | `vmbr0` | Netzwerk-Bridge |
| `--ip <dhcp\|adresse/cidr>` | `dhcp` | `dhcp` oder eine feste Adresse wie `10.0.0.50/24` |
| `--gateway <ip>` | – | Standard-Gateway, nur bei fester `--ip` |
| `--memory <MB>` | `256` | Arbeitsspeicher des Containers |
| `--disk <GB>` | `4` | Größe der Container-Platte |
| `--allow-ceph-storage` | aus | Ceph-gestützten `--storage` zulassen |

Einen Storage auf Ceph lehnt der Installer sonst ab: Der Container muss weiterlaufen, während
der Cluster verschwindet, den er herunterfährt. Sobald der Pool `min_size` verliert, antwortet
auch seine eigene Platte nicht mehr.

</details>

PVE-UPS steht auch auf [community-scripts.org](https://community-scripts.org/).

### Mit Docker

Das Image ist Multi-Arch (`amd64`, `arm64`, `arm/v7`) und läuft damit auch auf einem
Raspberry Pi:

```bash
curl -fsSLO https://raw.githubusercontent.com/ffind-dev/pve-ups/main/docker-compose.example.yml
mv docker-compose.example.yml docker-compose.yml
docker compose up -d
```

<details>
<summary><b>Was mit Docker anders ist</b></summary>

- **Updates** kommen als neues Image: `docker compose pull && docker compose up -d`.
  Konfiguration und Ereignisprotokoll bleiben in den beiden Volumes erhalten.
- **Uhrzeit und Zeitzone** sind Sache des Docker-Hosts. `TZ` am Container setzen, sonst läuft
  der Zeitplan des Selbsttests in UTC.
- **Liegt das eigene Netz innerhalb von `172.17.0.0/16` – `172.31.0.0/16`**, den Adresspool von
  Docker *vor* dem ersten Start verschieben, sonst erreicht der Container dort keine Geräte. In
  `/etc/docker/daemon.json`:
  `{"bip":"10.210.0.1/24","default-address-pools":[{"base":"10.211.0.0/16","size":24}]}`,
  danach `systemctl restart docker`.

Alles andere funktioniert wie im LXC.

</details>

### Erste Schritte

1. **`http://<adresse>:8080`** öffnen und ein Passwort setzen.
2. Unter **Einstellungen** die USVs und Ziele anlegen. Jeder Eintrag hat einen Knopf **Testen**.
3. Läuft PVE-UPS auf einem der Ziele, dort **Hier läuft PVE-UPS** anhaken: Dieses Ziel geht
   immer zuletzt. In einem Cluster, dessen Gäste zuerst gestoppt werden, stattdessen den
   Container unter **Auslöser** auswählen, damit er nie selbst gestoppt wird.
4. Mit der **Simulation** ausprobieren. Solange **Dry-Run** an ist (Standard), fährt nie etwas
   herunter.
5. Wenn alles passt, Dry-Run unter **Auslöser** ausschalten. In der Kopfleiste steht dann
   **Scharf**.

## Ziele anbinden

| | Proxmox VE | Proxmox Backup Server | Jede andere Maschine |
|---|---|---|---|
| Typ | Proxmox VE | Proxmox Backup Server | SSH (Beta) |
| Adresse | `https://<ip>:8006` | `https://<ip>:8007` | Host und Port |
| Zugang | API-Token | API-Token | Schlüsselpaar oder Passwort |
| Recht | `Sys.PowerMgmt` auf `/nodes` | `Sys.PowerManagement` auf `/system/status` | darf den Shutdown-Befehl ausführen |

Jedes Ziel braucht **seine eigene Adresse**. Der Shutdown geht an die Maschine dahinter, und
ein Knoten, der schon aus ist, kann den Befehl nicht an andere weiterreichen.

### Proxmox VE

Einmal in einer Node-Shell ausführen, als root. Im Cluster genügt einmal auf einem beliebigen
Knoten:

```bash
pveum user add ups@pve
pveum role add UpsShutdown -privs "Sys.PowerMgmt"
pveum acl modify /nodes -user ups@pve -role UpsShutdown
pveum user token add ups@pve shutdown --privsep 0
```

Der letzte Befehl gibt die Token-ID (`ups@pve!shutdown`) und das Secret aus, das nur dieses
eine Mal erscheint. **TLS-Zertifikat prüfen** aus lassen, solange der Host das selbstsignierte
Zertifikat von Proxmox nutzt. Die Cluster-Optionen brauchen weitere Rechte; **Testen** nennt die
fehlenden.

### Proxmox Backup Server

In der Shell des Backup Servers ausführen. Benutzer und Token brauchen beide den Eintrag, und
nur die Rolle `Admin` enthält das Recht:

```bash
proxmox-backup-manager user create ups@pbs
proxmox-backup-manager user generate-token ups@pbs shutdown
proxmox-backup-manager acl update /system/status Admin --auth-id 'ups@pbs'
proxmox-backup-manager acl update /system/status Admin --auth-id 'ups@pbs!shutdown'
```

> [!WARNING]
> **Einen produktiven Backup Server nur nach gründlicher Abwägung anbinden.** Das ist ein
> `Admin`-Token, und er liegt in genau der Umgebung, deren Kompromittierung die Backups
> überstehen sollen. Besser: eine eigene PVE-UPS-Instanz in einem getrennten
> Management-Segment, oder der Backup Server übersteht kurze Ausfälle an seiner eigenen USV.

### Jede andere Maschine per SSH

Linux beliebiger Distribution, ein NAS, BSD, Windows mit OpenSSH. PVE-UPS meldet sich an und
führt einen Shutdown-Befehl aus, eine Vorlage oder einen eigenen, wahlweise über `sudo`.

- **Ein Schlüsselpaar je Ziel**, auf der Appliance erzeugt. Die Seite zeigt die Zeile für
  `authorized_keys`, schon auf den Shutdown-Befehl beschränkt.
- **Der Host-Key ist festgepinnt**: Der erste Klick auf **Testen** zeigt den Fingerabdruck zum Bestätigen.
  An einen Server mit unbestätigtem oder geändertem Schlüssel geht nichts.
- **Der Test führt den Befehl nie aus.** Einmal von Hand prüfen, ob das Konto herunterfahren
  darf, etwa mit `sudo -n -l systemctl poweroff`.

## Wann heruntergefahren wird

Jede USV wird für sich ausgewertet. **Eine** Bedingung genügt; ein leeres Feld schaltet sie ab,
und jede USV kann eigene Werte haben:

| Bedingung | Standard |
|---|---|
| Auf Akku länger als | 600 s |
| Restlaufzeit unter | 10 min |
| Ladung unter | 30 % |
| Die USV meldet „Akku schwach“ | an |

Ein Ziel mit mehreren USVs fährt herunter, wenn **alle** kritisch sind (UND, redundante
Netzteile) oder sobald es **eine** ist (ODER). Ziele derselben Stufe gehen gleichzeitig, die
Maschine mit PVE-UPS immer zuletzt.

**Im Zweifel sicher**

- **Eine unerreichbare USV ist ein Alarm, kein Stromausfall.** Von sich aus löst das nie einen
  Shutdown aus, außer es ist so eingestellt. Ein laufender Countdown läuft weiter.
- **Die Zeit auf Akku misst PVE-UPS selbst**, statt sie von der USV zu übernehmen. Sie übersteht
  einen Neustart.
- **Ziele halten sich nicht gegenseitig auf**: Jeder Aufruf hat eine harte Frist, und ein
  gescheiterter Shutdown wird dreimal versucht.
- **Von selbst wieder bereit**, sobald jede USV fünf Minuten am Netz war.
- **Dry-Run fällt auf**: Übersicht, Ereignisprotokoll und `/api/health` nennen ihn, solange er
  an ist.
- Der Dienst läuft **unprivilegiert**, und Zugangsdaten verlassen die Appliance nie über die
  API.

## Funktionen

**Sehen, was passiert**
- Übersicht mit jeder USV, jedem Ziel und der Versorgung dazwischen, live
- Verlauf von Restlaufzeit, Last, Ladung, Leistung und Eingangsspannung, mit Ausfällen und
  CSV-Export
- Simulation eines Ausfalls mit der echten Shutdown-Logik; gesendet wird nichts
- Wiedergabe jedes aufgezeichneten Ausfalls, mit dem Grund jeder Entscheidung

**Cluster** (Beta)
- Bereitet einen Proxmox-VE-Cluster vor, bevor der erste Knoten ausgeht: entschärft den
  HA-Manager (ab Proxmox VE 9.2) und stoppt auf Wunsch zuerst alle Gäste
- Hyperkonvergente Cluster: erst die Gäste, dann die Ceph-Wartungsflags
- Zwei Räume: Fällt nur in einem der Strom aus, übernimmt HA im anderen
- Jeder Schritt wird geprüft und ist zeitlich begrenzt; **Cluster wiederherstellen** macht ihn
  danach rückgängig

**Bescheid bekommen**
- Webhooks für Teams, Slack, Discord, ntfy, Klartext, Status-JSON oder eine eigene Vorlage
- E-Mail mit STARTTLS oder TLS; beides mit Filter nach Schwere und Test-Knopf
- Ein fester Code für jedes Ereignis, im Handbuch erklärt
- `/api/status` und `/api/health` fürs Monitoring, ohne Anmeldung und ohne Zugangsdaten

**Betreiben**
- Ein Test für jede USV, jedes Ziel und jeden Kanal. Er nennt, was fehlt und welchen Auslöser
  die USV nicht bedienen kann
- Regelmäßiger Selbsttest aller Ziele
- Auf Wunsch: USV-Ausgang nach dem Shutdown abschalten (NUT), damit die Maschinen mit dem Netz
  wieder starten
- Export und Import der Konfiguration, Updates per Upload

## Screenshots

| | |
|---|---|
| ![Details einer USV](Screenshots/ups-details.png)<br>**USV-Details**: Messwerte neben dem Auslöser, mit dem sie verglichen werden | ![Simulation](Screenshots/simulation.png)<br>**Simulation**: was passieren würde, und warum |
| ![Verlauf](Screenshots/history.png)<br>**Verlauf**: Messwerte und Ausfälle über die Zeit | ![Wiedergabe](Screenshots/outage-replay.png)<br>**Wiedergabe**: ein aufgezeichneter Ausfall, Schritt für Schritt |
| ![Ziele](Screenshots/settings-targets.png)<br>**Ziele**: wer wovon versorgt wird, und die Reihenfolge | ![Einstellungen einer USV](Screenshots/settings-ups.png)<br>**Eine USV**: Verbindung und eigene Schwellen |
| ![Cluster-Knoten](Screenshots/settings-cluster-node.png)<br>**Ein Cluster-Knoten**: Token, Stromversorgung, Cluster-Optionen | ![SSH-Ziel](Screenshots/settings-ssh.png)<br>**Ein Ziel per SSH**: beschränkter Schlüssel, festgepinnter Host-Key |
| ![Auslöser](Screenshots/settings-triggers.png)<br>**Auslöser**: wann heruntergefahren wird | ![Webhook](Screenshots/settings-webhook.png)<br>**Ein Webhook**: mit eigener Vorlage |

## Dokumentation

Das Handbuch ist eingebaut: das **?** in der Kopfleiste, auf Deutsch und Englisch, mit Suche und
einer Liste aller Ereignisse. Das zum neuesten Release steht auch
[online](https://ffind-dev.github.io/pve-ups/handbuch.html). Es behandelt jede Einstellung, NAS-Systeme als NUT-Server, die
Rechte für Cluster, Ceph, zwei Räume und das Abschalten der USV.

![Handbuch: Kapitel links, Inhalt in der Mitte](Screenshots/manual.png)

## Updates

`pve-usv-<version>.tar.gz` von der
[Release-Seite](https://github.com/ffind-dev/pve-ups/releases) laden und unter
**Einstellungen → System** hochladen. Die Konfiguration bleibt erhalten, und vor jedem Update
wird eine Kopie davon angelegt. Mit Docker das neue Image ziehen.

**Kein Nach-Hause-Telefonieren:** PVE-UPS fragt nie ungebeten im Internet nach Updates. **Jetzt
prüfen** sieht einmal auf GitHub nach einer neueren Version; eine tägliche Prüfung lässt sich
einschalten und ist anfangs aus. Beides zeigt nur einen Link; mit der täglichen
Prüfung meldet auch `/api/status` eine neue Version.

> [!NOTE]
> Das Produkt heißt PVE-UPS, Dienst und Pfade heißen `pve-usv` (`systemctl status pve-usv`,
> `/etc/pve-usv/config.yaml`, `/var/lib/pve-usv/`). So bleiben bestehende Installationen
> kompatibel.

## Warum nicht einfach NUT?

[NUT](https://networkupstools.org/) unterstützt sehr viel Hardware. Mehrere Proxmox-Hosts damit
herunterzufahren heißt aber: Konfigurationsdateien und Skripte auf jedem davon. PVE-UPS ist eine
Appliance mit Oberfläche und nutzt NUT dort, wo es stark ist: als Treiber für USB- und serielle
Geräte. Schwellen und Entscheidungen bleiben in PVE-UPS, wo man sie sieht.

## Grenzen

- Abhängigkeiten zwischen Cluster-Knoten und Quorum werden nicht verwaltet; die Reihenfolge
  legen die Stufen fest.
- Proxmox Mail Gateway und Datacenter Manager haben keine eigene Anbindung.
- Andere Hersteller-MIBs als APC und CyberPower werden nicht unterstützt; so eine USV braucht
  RFC 1628 oder einen NUT-Treiber. USB und seriell gehen nur über NUT oder apcupsd.
- NUT und apcupsd übertragen unverschlüsselt. Nur in vertrauenswürdigen Netzen verwenden.

## Entwicklung

Python 3.11 oder neuer. Hardware ist nicht nötig:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest --ignore=tests/ui

# Browser-Tests der Oberfläche
pip install -e ".[ui]" && playwright install chromium
pytest tests/ui

# mit einer simulierten USV starten
snmpsim-command-responder --data-dir=./snmpdata --agent-udpv4-endpoint=127.0.0.1:1161
PVE_USV_CONFIG=./dev-config.yaml PVE_USV_DB=./dev-events.db python -m app.main   # http://127.0.0.1:8080
```

<details>
<summary><b>Simulierte USVs</b></summary>

| Quelle | Start | Verbinden mit |
|---|---|---|
| SNMP, RFC 1628 | `snmpsim-command-responder` wie oben | Port 1161, Community `public` (Netz) oder `battery` (Ausfall) |
| SNMP, nur APC | wie oben | Community `apc` oder `apc-battery` |
| SNMP, nur CyberPower | wie oben | Community `cyberpower` oder `cyberpower-battery` |
| NUT | `python -m tests.nutsim --port 3493 --scenario battery` | USV-Name `ups`; Szenarien `mains`, `battery`, `low`, `sparse` |
| apcupsd | `python -m tests.apcupsdsim --port 3551 --scenario battery` | Szenarien `mains`, `battery`, `low`, `shutting`, `commlost`, `stale`, `legacy` |

</details>

## Lizenz

MIT, © 2026 Florian Finder. Siehe [LICENSE](LICENSE).

<sub>Entwickelt mit KI-Unterstützung.</sub>
