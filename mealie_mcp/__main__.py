"""Entry point: configuration from the environment, then serve MCP over streamable HTTP."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from .access import AccessJWTMiddleware
from .mealie import Mealie
from .server import Recipes, build_server

log = logging.getLogger("mealie_mcp")


def _flag(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes"}


def _list(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


def build_app():
    token_file = Path(os.environ.get("MEALIE_TOKEN_FILE", "/var/run/secrets/mealie/token"))
    token = token_file.read_text().strip()
    url = os.environ.get("MEALIE_URL")
    if not url:
        sys.exit("MEALIE_URL is required, e.g. http://mealie:9000")
    mealie = Mealie(url, token)
    recipes = Recipes(
        mealie,
        public_url=os.environ.get("MEALIE_PUBLIC_URL") or url,
        require_category=_flag("REQUIRE_CATEGORY", False),
    )
    guide = os.environ.get("HOUSE_GUIDE_FILE")
    hosts = _list("ALLOWED_HOSTS")
    security = TransportSecuritySettings(enable_dns_rebinding_protection=bool(hosts), allowed_hosts=hosts)
    app = build_server(recipes, Path(guide) if guide else None).streamable_http_app(
        stateless_http=True, json_response=True, transport_security=security, host="0.0.0.0"
    )

    if not _flag("REQUIRE_ACCESS_JWT", True):
        log.warning("REQUIRE_ACCESS_JWT=false: requests are not checked for a Cloudflare Access assertion")
        return app
    team, aud = os.environ.get("CF_ACCESS_TEAM_DOMAIN"), os.environ.get("CF_ACCESS_AUD")
    if not team or not aud:
        sys.exit("CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD are required (or set REQUIRE_ACCESS_JWT=false)")
    return AccessJWTMiddleware(app, team_domain=team, audience=aud, allowed_emails=set(_list("ALLOWED_EMAILS")))


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(
        build_app(),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
        proxy_headers=False,
        server_header=False,
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )


if __name__ == "__main__":
    main()
