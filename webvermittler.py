#!/usr/bin/env python3
"""Weck-Vermittler für eine Web-App auf dem PC (z. B. Paperless-ngx): Heimserver Port WEB_PORT
-> PC WEB_ZIEL_PORT. Einstellungen in ~/.config/standpc/standpc.conf (WEB_NAME, WEB_PORT, WEB_ZIEL_PORT).

- PC an: alles wird durchgereicht (auch große Up-/Downloads, gestreamt).
- PC aus: er wird im Hintergrund geweckt; der Browser bekommt eine Warteseite,
  die sich alle 10 s neu lädt, bis die App antwortet (1–2 min).
- Solange die App benutzt wird, hält eine Anmeldung WEB_NAME (30 min, laufend
  verlängert) den PC an. Danach greift die normale Ausschalt-Automatik.
"""
import http.client
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import importlib.util as _iu
_s = _iu.spec_from_file_location("standpc", Path(__file__).with_name("standpc.py"))
_standpc = _iu.module_from_spec(_s)
_s.loader.exec_module(_standpc)
NAME = _standpc.K.get("WEB_NAME", "webapp")
ZIEL = (_standpc.IP, int(_standpc.K.get("WEB_ZIEL_PORT", 8000)))
PORT = int(_standpc.K.get("WEB_PORT", 8010))
STANDPC = str(Path(__file__).with_name("standpc.py"))
ANMELDUNG_MIN = 30
VERLAENGERN_ALLE_S = 120

_letzte_anmeldung = 0.0
_sperre = threading.Lock()
_weckt = threading.Event()

WARTESEITE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="10"><meta name="viewport" content="width=device-width">
<title>{name} startet …</title>
<style>body{font-family:sans-serif;max-width:32em;margin:4em auto;padding:0 1em;color:#333}</style>
</head><body><h1>{name} startet …</h1>
<p>Der PC wird gerade eingeschaltet. Das dauert etwa 1–2 Minuten.</p>
<p>Diese Seite lädt sich alle 10 Sekunden neu und zeigt {name}, sobald es bereit ist.</p>
</body></html>"""


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def ziel_erreichbar():
    try:
        c = http.client.HTTPConnection(*ZIEL, timeout=2)
        c.request("HEAD", "/")
        c.getresponse().read()
        return True
    except OSError:
        return False


def anmelden_im_hintergrund():
    """Anmeldung erneuern (weckt den PC, falls aus). Höchstens alle 2 min, nie blockierend."""
    global _letzte_anmeldung
    with _sperre:
        if time.time() - _letzte_anmeldung < VERLAENGERN_ALLE_S:
            return
        _letzte_anmeldung = time.time()

    def arbeit():
        _weckt.set()
        try:
            subprocess.run([STANDPC, "an", NAME, "--ports", str(ZIEL[1]),
                            "--stunden", str(ANMELDUNG_MIN / 60)], capture_output=True)
        finally:
            _weckt.clear()

    threading.Thread(target=arbeit, daemon=True).start()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def antwort(self, code, body, typ):
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Retry-After", "10")
        self.end_headers()
        self.wfile.write(body)

    def weiterleiten(self):
        anmelden_im_hintergrund()
        if not ziel_erreichbar():
            if not _weckt.is_set():
                log(f"{self.command} {self.path.split('?')[0]}: PC aus, wecke ihn")
            # Anfrage-Inhalt verwerfen, damit die Verbindung sauber bleibt
            laenge = int(self.headers.get("Content-Length") or 0)
            if laenge:
                self.rfile.read(laenge)
            if self.command == "GET" and "text/html" in (self.headers.get("Accept") or ""):
                return self.antwort(503, WARTESEITE.replace("{name}", NAME).encode(), "text/html; charset=utf-8")
            return self.antwort(503, b'{"detail":"PC startet, bitte gleich erneut versuchen"}',
                                "application/json")

        if (self.headers.get("Upgrade") or "").lower() == "websocket":
            return self.tunnel()

        c = http.client.HTTPConnection(*ZIEL, timeout=600)
        kopf = {k: v for k, v in self.headers.items() if k.lower() not in ("connection", "keep-alive")}
        laenge = self.headers.get("Content-Length")
        try:
            c.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            for k, v in kopf.items():
                c.putheader(k, v)
            c.endheaders()
            if laenge:  # Hochladen gestreamt weiterreichen
                rest = int(laenge)
                while rest > 0:
                    stueck = self.rfile.read(min(65536, rest))
                    if not stueck:
                        break
                    c.send(stueck)
                    rest -= len(stueck)
            r = c.getresponse()
        except OSError as e:
            return self.antwort(502, f"{NAME} nicht erreichbar: {e}".encode(), "text/plain; charset=utf-8")

        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in ("transfer-encoding", "connection", "content-length", "keep-alive"):
                self.send_header(k, v)
        if self.command == "HEAD" or r.status in (204, 304):
            self.send_header("Content-Length", "0")
            self.end_headers()
            r.read()
            return
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        while True:
            stueck = r.read1(65536)
            if not stueck:
                break
            self.wfile.write(b"%x\r\n%s\r\n" % (len(stueck), stueck))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    def tunnel(self):
        """Websocket (Live-Meldungen): Anfrage roh weitergeben, dann beide Richtungen durchreichen."""
        try:
            ziel = socket.create_connection(ZIEL, timeout=10)
        except OSError:
            return self.antwort(502, b"", "text/plain")
        ziel.settimeout(None)
        kopf = f"{self.command} {self.path} HTTP/1.1\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in self.headers.items()) + "\r\n"
        ziel.sendall(kopf.encode("latin-1"))
        quelle = self.connection
        quelle.settimeout(None)

        def pumpe(von, nach):
            try:
                while (d := von.recv(65536)):
                    nach.sendall(d)
            except OSError:
                pass
            for s in (von, nach):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        t = threading.Thread(target=pumpe, args=(ziel, quelle), daemon=True)
        t.start()
        pumpe(quelle, ziel)
        t.join()
        ziel.close()
        self.close_connection = True

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = weiterleiten


if __name__ == "__main__":
    log(f"Weck-Vermittler für {NAME} auf Port {PORT} -> {ZIEL[0]}:{ZIEL[1]}")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
