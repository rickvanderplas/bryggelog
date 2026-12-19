<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/logo-dark.png">
    <img src="images/logo-light.png" alt="Bryggelog" width="440">
  </picture>
</p>

A small Home Assistant app for logging home fermentation: cider, beer, mead and wine.
Track your batches, record gravity and temperature readings, and see how fermentation is progressing — right from the Home Assistant sidebar.

## Features

- **Batches** with name, type, start date, volume, yeast, original gravity (OG) and notes.
- **Readings** of specific gravity (SG), temperature and a short note.
- **Calculated automatically:** current SG, ABV, apparent attenuation, day count and a gravity chart.
- **Stable-gravity hint** when SG has stayed within 0.001 for about three days.
- **Finish a batch** with an end date, a final status (done or bottled) and an optional final gravity (FG). Finished batches show their duration and final numbers, and can be reopened.
- **Flexible SG input:** `1.050`, `1,050`, `1050` or `50` (gravity points) all mean the same.
- Light and dark mode, follows your system setting.

## Installation

1. In Home Assistant, go to **Settings → Apps → App store**.
2. Open the menu (⋮) → **Repositories** and add:
   ```
   https://github.com/rickvanderplas/bryggelog
   ```
3. Find **Bryggelog** in the store, install it and start it.
4. Open it from the sidebar.

Supported architectures: `amd64` and `aarch64`.

## Usage

1. Click **+ New batch** and enter the name, start date and OG.
2. Add a reading whenever you take a gravity sample.
3. When fermentation is complete, click **Finish batch**. Pick the end date and status, and optionally enter the FG; if you leave it empty, the last reading is used.
4. Made a mistake? **Reopen** brings the batch back to active.

### Calculations

| Value | Formula |
|---|---|
| ABV | (OG − SG) × 131.25 |
| Apparent attenuation | (OG − SG) / (OG − 1) × 100 |

For a finished batch with an FG, that FG is used as SG.

## Data and privacy

All data stays on your Home Assistant, in an SQLite database at `/data/bryggelog.db` inside the app. It is included in Home Assistant backups. The app is only reachable through the Home Assistant sidebar (ingress); it has no other open port.

## Development

The app has no dependencies beyond the Python standard library.

```
bryggelog/
├── config.yaml          # app manifest
├── icon.png, logo.png   # shown in the Home Assistant app store
├── Dockerfile
├── DOCS.md              # documentation shown in Home Assistant
├── CHANGELOG.md
└── app/
    ├── server.py        # HTTP server and JSON API
    └── static/index.html
```

Run it locally:

```bash
DATA_DIR=./data PORT=8099 python3 bryggelog/app/server.py
```

Then open <http://localhost:8099>.

### API

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/batches` | List batches with stats |
| `POST` | `/api/batches` | Create a batch |
| `GET` | `/api/batches/{id}` | Batch with readings and stats |
| `PUT` | `/api/batches/{id}` | Update a batch |
| `DELETE` | `/api/batches/{id}` | Delete a batch and its readings |
| `POST` | `/api/batches/{id}/finish` | Finish a batch (`end_date`, `status`, optional `fg`) |
| `POST` | `/api/batches/{id}/reopen` | Make a finished batch active again |
| `POST` | `/api/batches/{id}/measurements` | Add a reading |
| `DELETE` | `/api/measurements/{id}` | Delete a reading |
