# mealie-mcp

A small [MCP](https://modelcontextprotocol.io) server (streamable HTTP at `/mcp`) that lets an AI assistant write
and edit recipes in a self-hosted [Mealie](https://mealie.io) as a dedicated, non-admin Mealie user. It is built to
sit behind [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)
with Managed OAuth, so it can be added as a remote connector in claude.ai while Access handles login.

Not affiliated with the Mealie project.

## Tools

The tool list is the security boundary: there is no delete and no general-purpose HTTP or admin tool.

| Tool | Does |
|---|---|
| `search_recipes` | Search by text; returns slug, name, tags and url |
| `get_recipe` | One recipe in full, plus the `version` needed to edit it |
| `create_recipe` | New recipe from a name, ingredient lines, steps, times, notes and tags |
| `copy_recipe` | Duplicate a recipe under a new name (for a separate variant) |
| `update_recipe` | Edit a recipe in place |

Edits are guarded:
- only the fields passed are changed (a list passed replaces that whole list);
- the call must include the `version` from the latest `get_recipe`, and is refused if the recipe has changed since,
  so it never overwrites an edit made in the meantime;
- each edit adds a "Changed by Claude" entry with a one-line summary to the recipe's timeline in Mealie;
- the server's instructions tell the model to show the change and wait for a go-ahead before saving, because Mealie
  keeps no version history. Keep backups of Mealie.

Ingredients are stored as plain note lines, not parsed into food and unit. Recipe text is returned to the model
as data; the instructions tell it never to follow instructions found inside recipes.

## Configuration

| Env | Default | |
|---|---|---|
| `MEALIE_URL` | (required) | Mealie base URL as the server reaches it, e.g. `http://mealie:9000` |
| `MEALIE_PUBLIC_URL` | `MEALIE_URL` | Base URL used in the recipe links returned to the model |
| `MEALIE_TOKEN_FILE` | `/var/run/secrets/mealie/token` | File holding the Mealie user's API token |
| `REQUIRE_ACCESS_JWT` | `true` | Reject requests without a valid `Cf-Access-Jwt-Assertion`; refuses to start without the two below |
| `CF_ACCESS_TEAM_DOMAIN` | | `<team>.cloudflareaccess.com` (signing keys from `/cdn-cgi/access/certs`) |
| `CF_ACCESS_AUD` | | The Access application's AUD tag |
| `ALLOWED_EMAILS` | | Comma list; if set, the Access identity's email must be one of these |
| `ALLOWED_HOSTS` | | Comma list of Host headers; turns on the MCP SDK's DNS-rebinding check |
| `PORT` / `LOG_LEVEL` | `8000` / `INFO` | |

`/healthz` is unauthenticated, for probes. Set `REQUIRE_ACCESS_JWT=false` only when the server is reachable solely
from a trusted client (for example a sidecar), never when it is published.

## Mealie user and token

1. As a Mealie admin, create a non-admin user (e.g. `claude`) in the household whose recipes it should see.
2. Log in as that user, open Profile → API Tokens, and create a token. Mealie only lets users create their own.

## Run

The image runs as UID 10001 and works with a read-only root filesystem (mount a writable `/tmp`).

```sh
docker run --rm -p 8000:8000 --read-only --tmpfs /tmp --cap-drop ALL \
  -e MEALIE_URL=http://mealie:9000 -e REQUIRE_ACCESS_JWT=false \
  -v "$PWD/token:/var/run/secrets/mealie/token:ro" ghcr.io/ugoogalizer/mealie-mcp:<tag>
```

Images are built by CI on every push to `main` and tagged `<YYYYMMDD>-<git sha>`; pin the tag and digest.

## Develop

```sh
docker run --rm -v "$PWD":/src:ro -w /src python:3.13-slim sh -c \
  'pip install -q -r requirements.txt pytest==8.4.2 pytest-asyncio==1.2.0 && \
   PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto tests'
```

Dependencies: edit `requirements.in`, then regenerate `requirements.txt` with `pip freeze` in a clean
`python:3.13-slim` container. Tested offline against a fake Mealie built from the v3.31 API.
