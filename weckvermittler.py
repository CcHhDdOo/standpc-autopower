#!/usr/bin/env python3
"""Weck-Vermittler für Ollama: sitzt auf dem Heimserver (Port 11435) zwischen Open WebUI (oder einem
anderen Ollama-Client) und Ollama auf dem PC, der per Wake-on-LAN geweckt wird.

- Ist der PC an, wird alles einfach durchgereicht (auch gestreamte Antworten).
- Ist er aus und es kommt eine echte Anfrage (Chat, Generieren, …), wird er geweckt und die
  Anfrage danach weitergegeben (dauert dann 1–2 Minuten).
- Reine Abfragen wie die Modellliste weckt er NICHT: dafür antwortet der Vermittler mit der
  zuletzt gesehenen Liste. So weckt schon das Öffnen von Open WebUI den PC nicht.
"""
import http.client
import json
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import importlib.util as _iu
_s = _iu.spec_from_file_location("standpc", Path(__file__).with_name("standpc.py"))
_standpc = _iu.module_from_spec(_s)
_s.loader.exec_module(_standpc)
ZIEL = (_standpc.IP, int(_standpc.K.get("OLLAMA_PORT", 11434)))
PORT = int(_standpc.K.get("VERMITTLER_PORT", 11435))
ZWISCHENSPEICHER = Path.home() / ".local/state/standpc/ollama-zwischenspeicher.json"
NUR_LESEN = {"/api/tags", "/api/version", "/api/ps", "/v1/models", "/"}
STANDPC = str(Path(__file__).with_name("standpc.py"))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def ziel_erreichbar():
    try:
        c = http.client.HTTPConnection(*ZIEL, timeout=2)
        c.request("GET", "/api/version")
        c.getresponse().read()
        return True
    except OSError:
        return False


def speicher_lesen():
    try:
        return json.loads(ZWISCHENSPEICHER.read_text())
    except (OSError, ValueError):
        return {}


def speicher_schreiben(pfad, inhalt):
    d = speicher_lesen()
    d[pfad] = inhalt.decode("utf-8", "replace")
    ZWISCHENSPEICHER.parent.mkdir(parents=True, exist_ok=True)
    ZWISCHENSPEICHER.write_text(json.dumps(d))


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def antwort(self, code, body, typ="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def weiterleiten(self):
        pfad = self.path.split("?", 1)[0]
        laenge = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(laenge) if laenge else None

        if not ziel_erreichbar():
            if pfad in NUR_LESEN:
                gespeichert = speicher_lesen().get(pfad)
                if pfad == "/api/ps":
                    return self.antwort(200, b'{"models":[]}')
                if gespeichert is not None:
                    return self.antwort(200, gespeichert.encode())
                return self.antwort(503, b'{"error":"PC ist aus"}')
            log(f"{self.command} {pfad}: PC aus, wecke ihn")
            r = subprocess.run([STANDPC, "an", "ollama-anfrage", "--ports", str(ZIEL[1]), "--stunden", "0.25"])
            if r.returncode != 0:
                return self.antwort(503, '{"error":"PC startet nicht"}'.encode())
            for _ in range(30):  # Ollama braucht nach dem Start noch etwas
                if ziel_erreichbar():
                    break
                time.sleep(2)
            subprocess.run([STANDPC, "frei", "ollama-anfrage"])
        elif pfad not in NUR_LESEN:
            subprocess.run([STANDPC, "wecken", "ollama-anfrage"], capture_output=True)  # merkt nur Aktivität

        c = http.client.HTTPConnection(*ZIEL, timeout=900)
        kopf = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "transfer-encoding")}
        try:
            c.request(self.command, self.path, body=body, headers=kopf)
            r = c.getresponse()
        except OSError as e:
            return self.antwort(502, json.dumps({"error": f"Ollama nicht erreichbar: {e}"}).encode())

        if pfad in NUR_LESEN and self.command == "GET":
            inhalt = r.read()
            if r.status == 200:
                speicher_schreiben(pfad, inhalt)
            return self.antwort(r.status, inhalt, r.getheader("Content-Type", "application/json"))

        # gestreamt weiterreichen
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        while True:
            stueck = r.read1(65536)
            if not stueck:
                break
            self.wfile.write(b"%x\r\n%s\r\n" % (len(stueck), stueck))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    do_GET = do_POST = do_DELETE = do_PUT = do_HEAD = weiterleiten


if __name__ == "__main__":
    log(f"Weck-Vermittler auf Port {PORT} -> {ZIEL[0]}:{ZIEL[1]}")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
