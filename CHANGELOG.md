# Changelog

## [0.1.0] – 2026-11-28

First version.

- Dashboard of all Klipper printers via Moonraker: state, webcam, progress, ETA, temperatures
- Control per printer: pause/resume/cancel, emergency stop, firmware restart, home,
  temperatures, speed/flow, G-code console
- Files: list with thumbnails, start, delete; upload one G-code to several printers at once
- Fleet actions: pause all, emergency stop all
- Print history (fleet and per printer)
- Telegram notifications for print events
- Fluidd support: cameras from the Fluidd settings, link to each printer's Fluidd
- Login, German/English, light/dark "Rust" theme
- Proxmox installer that creates the LXC, `update` command inside the container
