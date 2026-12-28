# ETS2 Cockpit Dashboard

A low-latency **Mercedes-Benz Actros 5-inspired** second-screen cockpit dashboard, native road-following GPS map, and **MirrorCam + floating PiP trailer radar** for **Euro Truck Simulator 2 (ETS2)** on Android (USB or Wi-Fi).

Built to run smoothly even on older budget Android phones (`4–8 ms` ping over USB via `adb reverse`).

---

## Screenshots

| Actros 5 Glass Cockpit | Exact Road-Following GPS (`Z7`) | MirrorCam + Floating PiP Radar |
| :---: | :---: | :---: |
| ![Actros 5 Cockpit](docs/screenshots/cockpit-actros.png) | ![Native Road Alignment](docs/screenshots/map-z7-alignment.png) | ![Concept 3 MirrorCam PiP](docs/screenshots/rear-mirrorcam-pip.png) |

---

## Features

- **Minimal Glass Cockpit (`COCKPIT`):** sweeping translucent RPM/speed ribbon arcs, gear notch, air pressure, coolant temp, fuel/range, speed limit sign, read-only glowing telltale indicators, and a single centered `ENGINE START/STOP` button.
- **Exact Native ETS2 Map (`MAP`):** renders **2× supersampled dark steel-blue tiles directly from your own installed ETS2 game files** (`server/tile_renderer_162.py`) — zero stale/offset roads across reworked cities and DLCs. Collision-free highway shields (`A`/`E`), facility POIs (`F` Fuel, `P` Rest, `S` Service, `G` Garage, `D` Dealer, `B` Ferry), and city names.
- **Real Road-Following A\* Routing:**
  - Automatically routes active **freight-market jobs** to the destination company yard.
  - **Automatic `M`-map Pin Sync:** reads `stored_gps_ahead_waypoints` from your newest local ETS2 save (`autosave` / `quicksave`) using built-in Windows `bcrypt.dll` (`ScsC` AES-256-CBC + `zlib` + BSII / plain-text `SiiNunit`). Press `M` in ETS2, place a pin, close the map — the red road route syncs automatically (with a manual `SYNC PIN` button).
  - **Tap-to-Pin & 374-city `DEST` picker:** tap any road directly on the phone's `MAP` tab to route instantly.
- **MirrorCam + Floating PiP Trailer Radar (`REAR`):** auto-opens in reverse (`gear < 0`), keeping your **PC driver's camera untouched** (`PC CAM: OFF` default). Includes `F2 MIRRORS`, `MID F2`, `CAB+SIDE`, `3-WAY`, `FULL CAM`, `FULL RADAR`, `NIGHT BOOST`, and a live floating articulated trailer radar card with jackknife warning glow.
- **Full Switchboard (`CTRL`):** 30 direct-input scan-code buttons mapped to ETS2 actions.
- **Built-in On-Road Demo Mode:** preview gauges, routing, and reverse articulation along a real highway route without launching ETS2.
- **Auto-Launch Watcher (Windows):** `server/ets2_watcher.py` automatically starts the bridge server, sets up `adb reverse tcp:18765`, and opens the app when `eurotrucks2.exe` launches — and closes it cleanly when you quit ETS2 (optionally switching back to another Android app configured in `server/config.json`).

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
1. Extract/parse your ETS2 map data (e.g. using [TruckDash MapBuilder](https://github.com/truckermudgeon/maps) or compatible JSON export) into `downloads/ets2_parsed/` (`europe-cities.json`, `europe-pois.json`, plus road/prefab graph files).
2. Run:
   ```powershell
   python server/build_router.py
   ```
   This builds `server/ets2_router.pkl` (~190k nodes, ~370 cities, ~1.8k companies) and `server/cities.json`.

### 3. Install the Android app
- Download the latest APK from **Releases**, **or** build from `android/`:
  ```powershell
  cd android
  gradle assembleDebug
  adb install -r -t app\build\outputs\apk\debug\app-debug.apk
  ```

### 4. Start the PC server
Run `Start-ETS2-Dashboard.bat` (automatically forwards `adb reverse tcp:18765 tcp:18765` if your phone is connected via USB and starts `server/server.py`).

- **USB mode (recommended):** connects automatically via `ws://127.0.0.1:18765/ws` (`4–8 ms` ping).
- **Wi-Fi mode:** tap the connection pill or ⚙ Settings on the phone and enter your PC's LAN IP with port `18765`.

*(Optional)* Copy `server/config.example.json` to `server/config.json` to customize the port, `adbPath`, or an optional `returnAppPackage`/`returnAppActivity` to launch when quitting ETS2, then run `pythonw server/ets2_watcher.py` (or add a shortcut to `shell:startup`).

---

## Tips & Troubleshooting

- **Right mirror in `REAR` tab:** on standard 16:9 single-monitor setups, the physical right side mirror sits off-screen when looking straight ahead. Press **`F2`** in ETS2 (or tap **`MODES` → `TOGGLE F2 IN ETS2`**) to display both virtual mirrors cleanly without switching the driver's camera. Try **`MID F2`** for vanilla ETS2 placement or **`CAB+SIDE`** for physical cab mirrors.
- **Port conflict:** this project intentionally uses port **`18765`** to avoid conflicting with tools bound to `8765`.
- **Save-file pin sync:** `server/ets2_pin_reader.py` only performs **read-only** access to your local ETS2 save files. If you prefer plaintext saves without decryption, set `uset g_save_format "2"` in your ETS2 `config.cfg` — both formats are supported.
- **Custom keybindings:** edit `ACTION_KEYS` in `server/server.py` if you remapped keys in your ETS2 `controls.sii`.
- **ETS2 display mode:** use **Borderless Windowed** if capturing live rear mirrors or `GAME GPS`.

---

## Credits & Disclaimer

- Telemetry plugin support based on **[RenCloud/scs-sdk-plugin](https://github.com/RenCloud/scs-sdk-plugin)** (MIT).
- Save-file `ScsC` format compatibility uses standard community documentation (`SII_Decrypt`).
- *Euro Truck Simulator 2* is a trademark of **SCS Software**. This is an independent community tool and is not affiliated with or endorsed by SCS Software or Mercedes-Benz.

## License

Released under the [MIT License](LICENSE).
