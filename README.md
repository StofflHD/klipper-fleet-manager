# Klipper Fleet Manager (KFM)

One web UI for all your Klipper 3D printers. Runs in its own small LXC container on
Proxmox (like [LUM](https://github.com/StofflHD/LUM-lxc-update-manager)) and talks to
every printer through **Moonraker** – the same API Fluidd and Mainsail use. Nothing has to
be installed on the printers.

## Features

- **Dashboard** with a card per printer: state, live webcam, progress, layer, elapsed and
  remaining time (slicer estimate + progress), hotend/bed temperatures
- **Fleet actions**: pause all, emergency stop all
- **Per printer**: pause / resume / cancel, emergency stop, firmware restart, home,
  set temperatures (with PLA/PETG/ABS presets), speed and flow factor, G-code console
- **Files**: list (with slicer thumbnails), start, delete
- **Upload one G-code to several printers at once**, optionally start it right away on
  every idle printer
- **History** of the last prints across the fleet and per printer
- **Telegram** messages: print started / finished / cancelled / paused / error / printer
  went offline during a print
- Webcam: taken from Fluidd's camera settings automatically (Moonraker webcams API, or
  the Fluidd database for older Fluidd versions); can be overridden per printer
- Link to each printer's Fluidd
- Login, German and English, light/dark theme, works on the phone

## Install (on the Proxmox host)

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/StofflHD/klipper-fleet-manager/main/install.sh)
```

The installer creates an unprivileged Debian LXC (1 CPU, 512 MB RAM, 4 GB), installs the
app and sets the web UI login. Web UI: `http://<container-ip>:8080`.

Update: `update` inside the container, or `… install.sh) --update` on the host.

### Allow the container on the printers

Moonraker only accepts requests from trusted clients. On every printer open
`moonraker.conf` (Fluidd: *Configuration*) and add the container's IP:

```ini
[authorization]
trusted_clients:
    192.168.1.60/32
```

Restart Moonraker afterwards. Instead you can create an API key in Moonraker and enter
it for that printer in the web UI. A fixed IP for the container is recommended.

### Add printers

*Add printer* → name + the address you open Fluidd with (e.g. `http://192.168.1.50`), or
Moonraker directly (`http://192.168.1.50:7125`). *Test connection* shows the Klipper
state and Moonraker version.

## Configuration

`/opt/klipper-fleet-manager/.env`, all options with comments in
[.env.example](.env.example) (poll interval, upload limit, Telegram, login). Restart
afterwards: `systemctl restart klipper-fleet-manager`.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
KFM_DEMO=true KFM_DB_PATH=data/demo.db .venv/bin/uvicorn app.main:app --port 8091
```

Demo mode simulates four printers (login `admin` / `demo`).

## License

GPL-3.0
