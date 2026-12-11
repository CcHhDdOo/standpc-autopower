# standpc-autopower – wake the GPU PC only when something needs it

You have a small, always-on home server (mini PC / NUC) and a power-hungry desktop with a GPU
(Ollama, Whisper, image AI …). This tool lets the small server **wake the big PC via Wake-on-LAN
when a service needs it** and **shut it down again via SSH once nobody uses it** — but only if it
was switched on automatically. If you switched it on yourself, it stays on.

*Deutsch: siehe unten.*

## How it works

```bash
standpc an mydienst --ports 11434 --stunden 1 || exit 1   # register demand, wake, wait until ports are open
…                                                          # do the work (e.g. call Ollama)
standpc frei mydienst                                      # release
standpc status                                             # on/off, registrations, why it stays on
standpc pruefen --trocken                                  # would it shut down right now?
```

A user timer runs `standpc pruefen` every 5 minutes. The PC is shut down **only if all** of these hold:

1. it was woken by this tool (not switched on by hand),
2. no service has registered demand (`standpc an …`, with expiry time),
3. 20 min without keyboard/mouse (X11 idle time, remote desktop counts too),
4. 15 min with nothing on the GPU (`nvidia-smi`), no Ollama model loaded, optional Whisper unloaded,
5. no backup/update/apt/dpkg running, PC up for at least 20 min,
6. low general load: CPU < 15 %, disks < 2 MB/s, network < 1 MB/s (5-second measurement),
7. no other SSH session open.

The state is measured by a small Python snippet sent over SSH — nothing has to be installed on the PC.

### Wake proxy for Ollama (optional)

`weckvermittler.py` listens on port 11435 and forwards to Ollama on the PC (streaming included).
Point Open WebUI (or any Ollama client) at `http://<server>:11435`:

- PC on → everything is passed through.
- PC off and a real request (chat, generate) arrives → the PC is woken, the request waits (1–2 min) and is then answered.
- Read-only requests (model list, version) do **not** wake it: they are answered from a cache, so merely opening Open WebUI keeps the PC asleep.

### Wake proxy for a web app, e.g. Paperless-ngx (optional)

`webvermittler.py` listens on `WEB_PORT` (default 8010) and forwards to `WEB_ZIEL_PORT` on the PC
(default 8000), including uploads and websockets. Install with `./install.sh --web`.

- PC on → everything is passed through.
- PC off → it is woken in the background; the browser gets a waiting page that reloads every 10 s until the app answers.
- While the app is in use, a registration named `WEB_NAME` (30 min, renewed on use) keeps the PC on.

For Paperless-ngx set `PAPERLESS_URL=http://<server>:8010` so logins work through the proxy.

## Setup

On the server (Linux with systemd user services, Python 3, no extra packages):

```bash
git clone https://github.com/CcHhDdOo/standpc-autopower.git ~/standpc-autopower
cd ~/standpc-autopower && ./install.sh          # creates ~/.config/standpc/standpc.conf – edit it
./install.sh            # or ./install.sh --ollama to also start the wake proxy
loginctl enable-linger $USER                    # keep the timer running while logged out
```

On the PC:

- Enable Wake-on-LAN in BIOS (often: disable *ErP*, enable *Resume by PCI-E*) and in the NIC (`ethtool -s <nic> wol g`).
- SSH key login from the server; add a `Host` entry in the server's `~/.ssh/config` and put its name in `SSH_HOST`.
- Allow the SSH user to power off without password, e.g. a polkit rule
  `/etc/polkit-1/rules.d/50-remote-poweroff.rules`:

  ```js
  polkit.addRule(function(action, subject) {
    if ((action.id == "org.freedesktop.login1.power-off" ||
         action.id == "org.freedesktop.login1.power-off-multiple-sessions") &&
        subject.user == "YOUR_USER") return polkit.Result.YES;
  });
  ```
- For the keyboard/mouse idle check: X11 session with `libXss` (`libxss1`). Without it the PC is never shut down automatically (safe default).

Log: `~/.local/state/standpc/protokoll.log`.

---

## Deutsch

Ein kleiner Heimserver weckt den großen PC mit Grafikkarte per Wake-on-LAN, wenn ein Dienst ihn braucht
(`standpc an GRUND`), und schaltet ihn per SSH wieder aus, wenn er unbenutzt ist (keine Anmeldung,
20 min keine Tastatur/Maus, 15 min nichts auf der GPU, keine Updates/Backups, geringe Last).
Ausgeschaltet wird nur, was die Automatik eingeschaltet hat. Der Weck-Vermittler macht das Gleiche
automatisch für Open WebUI/Ollama. `webvermittler.py` tut das für eine Web-App wie Paperless-ngx
(Warteseite, solange der PC hochfährt; `./install.sh --web`). Einstellungen: `~/.config/standpc/standpc.conf`.

## License

MIT
