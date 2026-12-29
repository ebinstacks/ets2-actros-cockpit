# ETS2 Actros Cockpit Dashboard

A low-latency **Mercedes-Benz Actros 5-inspired** second-screen cockpit dashboard, native road-following GPS map, **MirrorCam + floating PiP trailer radar**, **3D CAD Blueprint + F1 Thermal Diagnostics**, and **CarPlay-style PC Media controller** for **Euro Truck Simulator 2 (ETS2)** on Android (USB or Wi-Fi).

Built to run smoothly even on older budget Android phones (`4–8 ms` ping over USB via `adb reverse`).

---

## Screenshots

| Actros 5 Cockpit + Brake Pressure | 3D Thermal Blueprint Diagnostics (`DMG`) | CarPlay Stage Media Control (`MEDIA`) |
| :---: | :---: | :---: |
| ![Actros 5 Cockpit](docs/screenshots/cockpit-actros.png) | ![3D Thermal Blueprint Diagnostics](docs/screenshots/dmg-3d-thermal.png) | ![CarPlay Stage Media Control](docs/screenshots/media-carplay.png) |

| Exact Road-Following GPS (`Z7`) | MirrorCam + Floating PiP Radar |
| :---: | :---: |
| ![Native Road Alignment](docs/screenshots/map-z7-alignment.png) | ![Concept 3 MirrorCam PiP](docs/screenshots/rear-mirrorcam-pip.png) |

---

## Features

- **Minimal Glass Cockpit (`COCKPIT`):** sweeping translucent RPM/speed ribbon arcs, gear notch, air reserve (`AIR`), live **brake application pressure (`BRK`)**, coolant temp (`TEMP`), fuel/range, speed limit sign, read-only glowing telltale indicators, and a single centered `ENGINE START/STOP` button.
- **Blueprint Top Bar:** sleek 3-column header with cyan connection pill, centered `COCKPIT | MAP | REAR | DMG | MEDIA | CTRL` tabs with gradient active underline, `DEMO` toggle, and live ping badge.
- **Exact Native ETS2 Map (`MAP`):** renders **2× supersampled dark steel-blue tiles directly from your own installed ETS2 game files** (`server/tile_renderer_162.py`) — zero stale/offset roads across reworked cities and DLCs. Collision-free highway shields (`A`/`E`), facility POIs (`F`/`P`/`S`/`G`/`D`/`B`), and city names.
- **Real Road-Following A\* Routing:**
  - Automatically routes active **freight-market jobs** to the destination company yard.
  - **Automatic `M`-map Pin Sync:** reads `stored_gps_ahead_waypoints` from your newest local ETS2 save (`autosave` / `quicksave`) using built-in Windows `bcrypt.dll` (`ScsC` AES-256-CBC + `zlib` + BSII / plain-text `SiiNunit`).
  - **Tap-to-Pin & 374-city `DEST` picker:** tap any road directly on the phone's `MAP` tab to route instantly.
- **MirrorCam + Floating PiP Trailer Radar (`REAR`):** auto-opens in reverse (`gear < 0`), keeping your **PC driver's camera untouched** (`PC CAM: OFF` default). Includes `F2 MIRRORS`, `MID F2`, `CAB+SIDE`, `3-WAY`, `FULL CAM`, `FULL RADAR`, `NIGHT BOOST`, and a live floating articulated trailer radar card with jackknife warning glow.
- **3D CAD Blueprint + F1 Thermal Diagnostics (`DMG`):**
  - **100% offline Three.js** WebGL engine with custom **GLSL Fresnel X-Ray rim-glow shader**, sweeping cyan laser scan beam, and angled SVG leader-line callouts (`ENGINE`, `WHEELS`, `TRAILER`).
  - **Exact vehicle wheel count, spacing, radius, steering & live lift-axle animation:** pulls directly from RenCloud `SCSTelemetry` (`4×2`, `6×2`, `6×4`, `8×4`, mods & 1–4+ axle trailers). Lift an axle (`U` in ETS2) and watch those exact 3D wheels rise off the grid with a cyan halo and live dynamic axle diagram.
  - **Instant zero-lag repair detection:** detects `F7` repairs immediately and snaps thermal glows, sparklines, and health ring back to `0.0%`.
  - **Brand-specific silhouettes:** Scania, Mercedes Actros (MirrorCam), Volvo FH, DAF XG, MAN TGX, Renault T, Iveco S-Way, and Conventional long-nose tractors (Kenworth/Peterbilt/Freightliner/Mack/Western Star).
  - **Symmetrical gradient rails:** health ring, `MAX WEAR`, `DELTA`, `CAB INTEGRITY`, `TRAILER STRUC`, live axle diagram, `AXLE LOAD BALANCING`, `BRAKE TEMP`, `CHASSIS TORQUE`, sparkline wear rows (`TIRES` / `ENGINE` / `TRAILER`), thermal scale, `RESET Δ`, and `SERVICE (F7)`.
- **Full-Bleed CarPlay Stage Media Tab (`MEDIA`):**
  - Live **Windows SMTC** Now Playing metadata (Spotify, YouTube, Brave, Chrome, VLC, Media Player) with embedded thumbnail reading + automatic 600×600 iTunes cover art fallback.
  - Full-bleed blurred translucent album cover backdrop behind a frosted glass control panel.
  - **Real Windows master volume slider (`0–100%`)** via CoreAudio (`server/volume.ps1`), mute toggle, transport controls, recently played history with mini covers, and `ETS2 RADIO (R)` shortcut.
- **Full Switchboard (`CTRL`):** 30 direct-input scan-code buttons mapped to ETS2 actions.
- **Built-in On-Road Demo Mode & Auto-Launch Watcher (`server/ets2_watcher.py`).**

---

## Requirements

- **Windows 10/11** PC with **Euro Truck Simulator 2**
- **Python 3.10+** (`pip install -r server/requirements.txt`)
- **[RenCloud `scs-sdk-plugin`](https://github.com/RenCloud/scs-sdk-plugin)** (`scs-telemetry.dll`) placed in:
  `<ETS2 Install>\bin\win_x64\plugins\scs-telemetry.dll`
- **Android 8+** phone (USB debugging recommended for lowest latency, or same Wi-Fi network)
- **Android SDK / Gradle 8.7 / JDK 17** (if building the APK from source)

---

## Quick Start

### 1. Install Python dependencies
```powershell
pip install -r server/requirements.txt
```

### 2. Generate your own ETS2 map & router data
Because SCS Software game assets are **not** redistributed in this repository, generate your own `server/ets2_router.pkl` and parsed JSONs from your legal copy of ETS2:
1. Extract/parse your ETS2 map data into `downloads/ets2_parsed/` (`europe-cities.json`, `europe-pois.json`, plus road/prefab graph files).
2. Run:
   ```powershell
   python server/build_router.py
   ```

### 3. Install the Android app
- Download `ets2-actros-cockpit-v1.1.0.apk` from **Releases**, **or** build from `android/`:
  ```powershell
  cd android
  gradle assembleDebug
  adb install -r -t app\build\outputs\apk\debug\app-debug.apk
  ```

### 4. Start the PC server
Run `Start-ETS2-Dashboard.bat` (forwards `adb reverse tcp:18765 tcp:18765` if your phone is connected via USB and starts `server/server.py`).

- **USB mode (recommended):** connects automatically via `ws://127.0.0.1:18765/ws` (`4–8 ms` ping).
- **Wi-Fi mode:** tap the connection pill or ⚙ Settings on the phone and enter your PC's LAN IP with port `18765`.

*(Optional)* Copy `server/config.example.json` to `server/config.json` to customize the port, `adbPath`, or an optional `returnAppPackage`/`returnAppActivity` to launch when quitting ETS2, then run `pythonw server/ets2_watcher.py`.

---

## Credits & Disclaimer

- Telemetry plugin support based on **[RenCloud/scs-sdk-plugin](https://github.com/RenCloud/scs-sdk-plugin)** (MIT).
- Bundled offline 3D rendering powered by **[Three.js](https://threejs.org/)** (`r128`, MIT).
- *Euro Truck Simulator 2* is a trademark of **SCS Software**. This is an independent community tool and is not affiliated with or endorsed by SCS Software or Mercedes-Benz.

## License

Released under the [MIT License](LICENSE).
