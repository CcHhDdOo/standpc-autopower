#!/usr/bin/env python3
"""Weckt einen PC (z. B. GPU-Rechner mit Ollama/Whisper) per Wake-on-LAN, wenn ein Dienst ihn braucht,
und schaltet ihn per SSH wieder aus, wenn ihn niemand mehr braucht. Läuft auf einem kleinen Dauerläufer
(Heimserver), Einstellungen in ~/.config/standpc/standpc.conf (siehe standpc.conf.beispiel).

  standpc an GRUND [--ports 9300,11434] [--stunden 3]   Bedarf anmelden, bei Bedarf wecken, warten bis bereit
  standpc frei GRUND                                    Bedarf abmelden
  standpc wecken GRUND                                  nur wecken (ohne Anmeldung, z. B. Weck-Vermittler)
  standpc pruefen                                       alle 5 min per Timer: ausschalten, wenn niemand ihn braucht
  standpc status                                        Zustand anzeigen

Ausgeschaltet wird NUR, wenn
  - die Automatik ihn eingeschaltet hat (selbst eingeschaltet = bleibt an),
  - kein Dienst ihn angemeldet hat,
  - seit 20 min niemand Tastatur/Maus benutzt hat,
  - seit 15 min nichts auf der Grafikkarte lief (Ollama, Whisper, …),
  - Backup und Systemupdates fertig sind und er mindestens 20 min läuft,
  - CPU unter 15 % und Festplatten unter 2 MB/s (allgemeine Auslastung).
"""
import fcntl
import json
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


def _konfig():
    """Einstellungen aus ~/.config/standpc/standpc.conf (SCHLÜSSEL=WERT), Umgebung hat Vorrang."""
    import os
    k = {}
    p = Path.home() / ".config/standpc/standpc.conf"
    if p.exists():
        for z in p.read_text().splitlines():
            z = z.strip()
            if z and not z.startswith("#") and "=" in z:
                a, b = z.split("=", 1)
                k[a.strip()] = b.strip().strip('"')
    for a, b in os.environ.items():
        if a.startswith("STANDPC_"):
            k[a[8:]] = b
    return k


K = _konfig()

IP = K.get("IP", "")
MAC = K.get("MAC", "")
BROADCAST = K.get("BROADCAST", "255.255.255.255")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", K.get("SSH_HOST", "standpc")]
# Whisper-Dienst (optional): URL mit /ping-Antwort {"geladen": true/false}, leer = nicht prüfen
WHISPER_URL = K.get("WHISPER_URL", "")
WHISPER_DIENST = K.get("WHISPER_DIENST", "")      # systemd-User-Dienst, dessen GPU-Grundlast ignoriert wird
# Systemdienste auf dem PC, während derer er nicht ausgeschaltet wird (Backup, Updates)
SYSTEMDIENSTE = K.get("SYSTEMDIENSTE", "apt-daily.service apt-daily-upgrade.service unattended-upgrades.service "
                      "mintupdate-automation-upgrade.service mintupdate-automation-autoremove.service").split()

ZUSTAND = Path.home() / ".local/state/standpc"
ANMELDUNGEN = ZUSTAND / "anmeldungen"
AUTO_AN = ZUSTAND / "automatisch-eingeschaltet"
LETZTE_AKTIVITAET = ZUSTAND / "letzte-aktivitaet"
PROTOKOLL = ZUSTAND / "protokoll.log"

LEERLAUF_BENUTZER_MIN = int(K.get("LEERLAUF_BENUTZER_MIN", 20))   # keine Tastatur/Maus
LEERLAUF_DIENSTE_MIN = int(K.get("LEERLAUF_DIENSTE_MIN", 15))     # nichts auf der Grafikkarte usw.
MIN_LAUFZEIT_MIN = int(K.get("MIN_LAUFZEIT_MIN", 20))             # nicht direkt nach dem Start ausschalten
WECK_WARTEZEIT_S = int(K.get("WECK_WARTEZEIT_S", 240))
MAX_CPU_PROZENT = float(K.get("MAX_CPU_PROZENT", 15))             # darüber gilt er als beschäftigt
MAX_PLATTEN_MB_S = float(K.get("MAX_PLATTEN_MB_S", 2.0))
MAX_NETZ_MB_S = float(K.get("MAX_NETZ_MB_S", 1.0))                # Downloads, Kopien übers Netz


def log(*a):
    zeile = datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(zeile, flush=True)
    ZUSTAND.mkdir(parents=True, exist_ok=True)
    with open(PROTOKOLL, "a", encoding="utf-8") as f:
        f.write(zeile + "\n")


def sperre():
    ZUSTAND.mkdir(parents=True, exist_ok=True)
    f = open(ZUSTAND / ".sperre", "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def port_offen(port, timeout=2):
    try:
        with socket.create_connection((IP, port), timeout=timeout):
            return True
    except OSError:
        return False


def laeuft():
    return port_offen(22) or subprocess.run(["ping", "-c1", "-W1", IP], capture_output=True).returncode == 0


def magic_packet():
    mac = bytes.fromhex(MAC.replace(":", ""))
    paket = b"\xff" * 6 + mac * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for ziel in (BROADCAST, "255.255.255.255"):
            s.sendto(paket, (ziel, 9))


def aktivitaet_merken():
    ZUSTAND.mkdir(parents=True, exist_ok=True)
    LETZTE_AKTIVITAET.write_text(str(int(time.time())))


def wecken(grund, ports=(22,)):
    """Weckt den PC, falls er aus ist, und wartet, bis die Ports offen sind."""
    with sperre():
        aktivitaet_merken()
        if not laeuft():
            log(f"wecke PC ({grund})")
            AUTO_AN.write_text(f"{int(time.time())} {grund}\n")
            magic_packet()
    ende = time.time() + WECK_WARTEZEIT_S
    naechstes_paket = time.time() + 60
    while time.time() < ende:
        if all(port_offen(p) for p in ports):
            return True
        if time.time() > naechstes_paket and not laeuft():
            magic_packet()
            naechstes_paket = time.time() + 60
        time.sleep(3)
    log(f"PC nicht bereit nach {WECK_WARTEZEIT_S} s ({grund}, Ports {ports})")
    return False


def anmeldungen():
    ANMELDUNGEN.mkdir(parents=True, exist_ok=True)
    gueltig = {}
    for f in ANMELDUNGEN.glob("*.json"):
        try:
            d = json.loads(f.read_text())
        except ValueError:
            f.unlink(missing_ok=True)
            continue
        if d["bis"] < time.time():
            log(f"Anmeldung '{f.stem}' abgelaufen, entfernt")
            f.unlink(missing_ok=True)
        else:
            gueltig[f.stem] = d
    return gueltig


def an(grund, ports, stunden):
    ANMELDUNGEN.mkdir(parents=True, exist_ok=True)
    (ANMELDUNGEN / f"{grund}.json").write_text(json.dumps(
        {"seit": int(time.time()), "bis": int(time.time() + stunden * 3600)}))
    return wecken(grund, ports)


def frei(grund):
    (ANMELDUNGEN / f"{grund}.json").unlink(missing_ok=True)
    aktivitaet_merken()  # ab jetzt beginnt die Wartezeit


# Läuft auf dem PC (per SSH), liefert den Zustand als JSON. Die Platzhalter füllt zustand_holen().
FUEHLER = r'''
import ctypes as c, json, subprocess, urllib.request, os
WHISPER_URL, WHISPER_DIENST, DIENSTE = __EINST__
def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()
z = {}
try:
    os.environ.setdefault("DISPLAY", ":0")
    os.environ.setdefault("XAUTHORITY", os.path.expanduser("~/.Xauthority"))
    x = c.CDLL("libX11.so.6"); s = c.CDLL("libXss.so.1")
    class I(c.Structure):
        _fields_ = [("w", c.c_ulong), ("st", c.c_int), ("k", c.c_int), ("til", c.c_ulong), ("idle", c.c_ulong), ("m", c.c_ulong)]
    x.XOpenDisplay.restype = c.c_void_p; s.XScreenSaverAllocInfo.restype = c.POINTER(I)
    d = x.XOpenDisplay(None)
    i = s.XScreenSaverAllocInfo()
    s.XScreenSaverQueryInfo(c.c_void_p(d), c.c_ulong(x.XDefaultRootWindow(c.c_void_p(d))), i)
    z["benutzer_leerlauf_s"] = i.contents.idle // 1000
except Exception as e:
    z["benutzer_leerlauf_s"] = None; z["x_fehler"] = str(e)[:100]
# Der Whisper-Dienst behält auch entladen ~90 MB CUDA-Kontext: ihn über "whisper_geladen" werten, nicht hier
whisper_pid = (sh(f"systemctl --user show {WHISPER_DIENST} -p MainPID --value") if WHISPER_DIENST else "") or "-"
z["gpu_prozesse"] = [l.split(",", 1)[1].strip() for l in
                     sh("nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader").splitlines()
                     if l and l.split(",", 1)[0].strip() != whisper_pid]
try:
    z["ollama_modelle"] = [m["name"] for m in json.load(urllib.request.urlopen("http://localhost:11434/api/ps", timeout=3))["models"]]
except Exception:
    z["ollama_modelle"] = []
try:
    z["whisper_geladen"] = bool(WHISPER_URL) and json.load(urllib.request.urlopen(WHISPER_URL, timeout=3)).get("geladen", False)
except Exception:
    z["whisper_geladen"] = False
z["systemdienste_aktiv"] = [d for d in DIENSTE if sh(f"systemctl is-active {d}") in ("active", "activating")]
z["paketverwaltung"] = bool(sh("pgrep -x 'apt|apt-get|dpkg|mintupdate-cli|aptdcon'"))
z["laufzeit_s"] = int(float(open("/proc/uptime").read().split()[0]))
# Allgemeine Auslastung über 5 Sekunden: CPU und Festplatten (fängt auch Unbekanntes ab)
import re, time
def cpu():
    w = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    return sum(w), w[3] + w[4]
def platten():
    s = 0
    for l in open("/proc/diskstats"):
        f = l.split()
        if re.fullmatch(r"sd[a-z]+|nvme\d+n\d+|vd[a-z]+", f[2]):
            s += (int(f[5]) + int(f[9])) * 512
    return s
def netz():
    s = 0
    for l in open("/proc/net/dev").readlines()[2:]:
        name, werte = l.split(":", 1)
        if name.strip() != "lo":
            f = werte.split()
            s += int(f[0]) + int(f[8])
    return s
c1, p1, n1 = cpu(), platten(), netz(); time.sleep(5); c2, p2, n2 = cpu(), platten(), netz()
gesamt = c2[0] - c1[0]
z["cpu_prozent"] = round(100 * (1 - (c2[1] - c1[1]) / gesamt), 1) if gesamt else 0
z["platten_mb_s"] = round((p2 - p1) / 5 / 1e6, 2)
z["netz_mb_s"] = round((n2 - n1) / 5 / 1e6, 2)
# Offene SSH-Sitzungen außer dieser Prüfung (z. B. jemand arbeitet dort, Download über SSH)
z["ssh_sitzungen"] = max(0, len(sh("pgrep -f '^sshd(-session)?: [a-z_]+@'").split()) - 1)
print(json.dumps(z))
'''


def zustand_holen():
    skript = FUEHLER.replace("__EINST__", repr((WHISPER_URL, WHISPER_DIENST, SYSTEMDIENSTE)), 1)
    r = subprocess.run(SSH + ["python3", "-"], input=skript, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:200])
    return json.loads(r.stdout)


def gruende_zum_anlassen(z, anm):
    """Liefert (Arbeit, Sperren): Arbeit startet die 15-min-Uhr neu, Sperren halten nur an."""
    g, sp = [], []
    if anm:
        g.append("angemeldet: " + ", ".join(anm))
    leer = z.get("benutzer_leerlauf_s")
    if leer is None:
        sp.append("Tastatur/Maus nicht lesbar")
    elif leer < LEERLAUF_BENUTZER_MIN * 60:
        sp.append(f"Benutzer zuletzt vor {leer // 60} min")
    if z["gpu_prozesse"]:
        g.append("Grafikkarte: " + ", ".join(p.rsplit("/", 1)[-1] for p in z["gpu_prozesse"]))
    if z["ollama_modelle"]:
        g.append("Ollama: " + ", ".join(z["ollama_modelle"]))
    if z["whisper_geladen"]:
        g.append("Whisper geladen")
    if z["systemdienste_aktiv"]:
        g.append("läuft: " + ", ".join(z["systemdienste_aktiv"]))
    if z["paketverwaltung"]:
        g.append("Paketverwaltung arbeitet")
    if z.get("cpu_prozent", 0) > MAX_CPU_PROZENT:
        g.append(f"CPU ausgelastet ({z['cpu_prozent']} %)")
    if z.get("platten_mb_s", 0) > MAX_PLATTEN_MB_S:
        g.append(f"Festplatte arbeitet ({z['platten_mb_s']} MB/s)")
    if z.get("netz_mb_s", 0) > MAX_NETZ_MB_S:
        g.append(f"Netzwerk aktiv ({z['netz_mb_s']} MB/s)")
    if z.get("ssh_sitzungen", 0) > 0:
        g.append(f"{z['ssh_sitzungen']} weitere SSH-Sitzung(en) offen")
    if z["laufzeit_s"] < MIN_LAUFZEIT_MIN * 60:
        sp.append(f"erst {z['laufzeit_s'] // 60} min an")
    return g, sp


def pruefen(trocken=False):
    with sperre():
        if not laeuft():
            # Merker erst löschen, wenn er älter als 10 min ist (sonst trifft es einen PC, der gerade hochfährt)
            if AUTO_AN.exists() and time.time() - AUTO_AN.stat().st_mtime > 600:
                AUTO_AN.unlink()
            return
        anm = anmeldungen()
        try:
            z = zustand_holen()
        except Exception as e:
            log(f"Zustand nicht lesbar: {e}")
            return
        arbeit, sperren = gruende_zum_anlassen(z, anm)
        if arbeit:
            aktivitaet_merken()
        seit = int(time.time()) - int(LETZTE_AKTIVITAET.read_text() if LETZTE_AKTIVITAET.exists() else 0)
        gruende = arbeit + sperren
        if not AUTO_AN.exists():
            gruende.append("selbst eingeschaltet")
        if not arbeit and seit < LEERLAUF_DIENSTE_MIN * 60:
            gruende.append(f"Dienste erst {seit // 60} min untätig")
        text = "bleibt an: " + "; ".join(gruende) if gruende else "schalte aus"
        (ZUSTAND / "letzte-pruefung").write_text(datetime.now().strftime("%H:%M ") + text + "\n")
        if gruende:
            if trocken:
                print(text)
            return
        if trocken:
            print("WÜRDE JETZT AUSSCHALTEN")
            return
        log(f"schalte PC aus (unbenutzt seit {seit // 60} min, Tastatur {z['benutzer_leerlauf_s'] // 60} min)")
        r = subprocess.run(SSH + ["systemctl", "poweroff"], capture_output=True, text=True)
        if r.returncode not in (0, 255):  # 255 = Verbindung beim Ausschalten abgerissen
            log(f"Ausschalten fehlgeschlagen: {r.stderr.strip()[:200]}")


def status():
    an_ = laeuft()
    print("PC:", "an" if an_ else "aus",
          "(von der Automatik eingeschaltet)" if an_ and AUTO_AN.exists() else "")
    for g, d in anmeldungen().items():
        print(f"  angemeldet: {g} bis {datetime.fromtimestamp(d['bis']):%H:%M}")
    if an_:
        pruefen(trocken=True)


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    if not IP or not MAC:
        sys.exit("Bitte IP und MAC in ~/.config/standpc/standpc.conf eintragen (siehe standpc.conf.beispiel).")
    befehl = a[0]
    if befehl == "an" and len(a) >= 2:
        ports = [22]
        stunden = 3.0
        if "--ports" in a:
            ports = [int(p) for p in a[a.index("--ports") + 1].split(",")]
        if "--stunden" in a:
            stunden = float(a[a.index("--stunden") + 1])
        sys.exit(0 if an(a[1], ports, stunden) else 1)
    if befehl == "frei" and len(a) == 2:
        return frei(a[1])
    if befehl == "wecken" and len(a) >= 2:
        sys.exit(0 if wecken(a[1]) else 1)
    if befehl == "pruefen":
        return pruefen(trocken="--trocken" in a)
    if befehl == "status":
        return status()
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
