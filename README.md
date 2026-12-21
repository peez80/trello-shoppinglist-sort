# Trello Shopping List Sorter

A lightweight, self-hosted web app (FastAPI + mobile-friendly Web UI with zero CDN dependencies) that sorts Trello checklists to match the walking route of your chosen supermarket.

## Overview

Shopping lists kept as Trello checklists tend to accumulate items in random order throughout the week, and manually reordering them in the Trello mobile app is tedious. This app lets you sort a Trello card's checklists with a single tap on your phone while Trello remains your shopping app.

Key features:
- **Multiple supermarkets**: Maintain a separate department walking order per store, and add or remove stores directly from the mobile Web UI.
- **AI item classification (no external AI API key)**: New or free-form items are classified into departments in a single batched `agy -p` call and cached locally in human-readable YAML.
- **Automatic route learning**: Detects manual item reorderings in Trello and updates the store's department order automatically (toggleable via `ENABLE_AI_LEARNING`).
- **Safe, non-destructive sorting**: Checked and unchecked items are sorted together according to the store's layout (checked items are not pushed to the bottom). Before writing back to Trello, strict validation ensures the exact same items (identical IDs, names, and states) are preserved—if anything diverges, the checklist remains untouched.
- **Docker-only workflow**: Both the application and test suite run completely inside Docker.

## Prerequisites

- Docker & Docker Compose
- Trello account with an API Key and Token
- Authenticated `agy` OAuth token file on the host (default: `~/.gemini/antigravity-cli/antigravity-oauth-token`); the `agy` CLI itself is installed directly in the Docker image

## 1. Configure `.env`

Copy the example configuration:

```bash
cp .env.example .env
```

Key variables in `.env`:

- `TRELLO_API_KEY`: Create a new Power-Up in the **Trello Power-Up Admin Portal** (`https://trello.com/power-ups/admin`) and generate the key under *API Key*.
- `TRELLO_TOKEN`: On the same page next to the API Key, generate a token via the *Token* link (grant read/write access to the desired boards).
- `TRELLO_DEFAULT_CARD_ID`: ID of the default shopping list card (e.g., from the `"id"` field at `https://trello.com/c/<ID>.json`).
- `TRELLO_BOARD_ID` *(optional)*: When set, the dropdown in the Web UI lists all open cards on the board; otherwise only `TRELLO_DEFAULT_CARD_ID` is shown.
- `APP_AUTH_TOKEN` *(required by default)*: Protects all `/api/*` endpoints via `Authorization: Bearer <token>` or `X-Auth-Token: <token>`. Startup fails closed if unset unless `ALLOW_UNAUTHENTICATED=true` is explicitly set for local development.
- `ENABLE_AI_LEARNING` *(default: `true`)*: Learns each store's department order from manual reorderings in Trello.
- `AGY_AUTH_TOKEN_FILE`: Host path to the `agy` OAuth token file (`antigravity-oauth-token`), which is mounted in isolation into the container (keeping local host sessions clean). The `agy` CLI is installed directly during the Docker build.
- **Container permissions (`uid=1000`):** The container runs as non-root user `app` (`uid=1000`, `gid=1000`). Ensure the host `./data` directory and `AGY_AUTH_TOKEN_FILE` are readable/writable by UID `1000` (e.g. `chown -R 1000:1000 ./data` when upgrading from an older root container).

> Never commit `.env`.

## 2. Start the App

```bash
docker compose up -d --build
```

The mobile Web UI is then available on your LAN at `http://<host-ip>:8000/` (port configurable via `APP_PORT`).

- If `APP_AUTH_TOKEN` is set, you can use direct links like `http://<host-ip>:8000/#token=<APP_AUTH_TOKEN>`—the hash token authorizes requests automatically without prompting (never sent in server logs) and is automatically stripped from the URL bar after loading. The `401` prompt also continues to work.
- On a smartphone, use *Add to Home Screen* to save the page as an app icon.

## 3. Run Tests

All tests run isolated inside the Docker container:

```bash
docker compose build && docker compose run --rm --no-deps app pytest -v
```

## 4. Edit Data Manually (`./data`)

The app stores all configuration and learned data as human-readable UTF-8 YAML in the mounted `./data` directory:

- `data/markets.yaml`: Contains all supermarkets and their `departments` order. Changes take effect immediately on the next sort run after saving.
- `data/item_cache.yaml`: Maps normalized item names to departments under `defaults`, with store-specific overrides under `market_overrides.<market_id>`.
- `data/snapshots.yaml`: Last sorted state per card/checklist used to detect manual reorderings (can be cleared to reset route learning).

## API Overview

- `GET /` – Mobile Web UI
- `GET /health` – Health check (`{"status": "ok"}`)
- `GET /api/markets` – List supermarkets
- `POST /api/markets` – Create a new supermarket (`{"name": "Rewe"}`)
- `DELETE /api/markets/{market_id}` – Delete a supermarket
- `GET /api/cards` – Available Trello cards including `default_card_id`
- `POST /api/sort` – Sort checklists (`{"market_id": "rewe", "card_id": null}`)
