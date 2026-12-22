# Pluggable Providers & Channels (`providers/custom.d/`)

TokenSpring loads built-in providers from `pool_store.py` **and** automatically merges any drop-in `*.json` files placed in `providers/custom.d/` at startup.

## Adding a New Provider / Channel in 30 Seconds

1. Copy `custom.d/example-provider.json.sample` to `custom.d/<your-provider>.json`.
2. Fill in `providerId`, `name`, `baseUrl`, `defaultModel`, `freeModels`, `freeTier`, `localEnvKeys`, and optional `billing`.
3. Restart `com.tokenspring.gateway` (or run `POST /api/auto/sync`).
4. Optional: If the provider supports browser key claiming, add a recipe block to `recipes/providers.json` and run `python3 scripts/sync_recipes.py`.

## Rules
- Set `"freeTier": false` for paid-only channels so `auto:free` will **never** accidentally route to them (only `auto:smart` with explicit budget guard or `auto:paid` can use them).
- Never put real API keys in `providers/custom.d/*.json`; keys belong in `data/pool.json` (gitignored) or `.env` (gitignored).
