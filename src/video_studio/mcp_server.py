"""MCP server (VS-07-009): lets an agent make videos through the HTTP API with the tenant's own API key.

It runs on the user's machine over stdio and holds no privileges of its own: it reads VS_API_URL and VS_API_KEY (or the
`video-studio login` config) and every call is an ordinary API request, so quotas and tenant isolation apply unchanged.
"""

import sys
from collections.abc import Callable

from video_studio.client import Client, ClientConfig, ClientError


def build_server(client_factory: Callable[[], Client] | None = None):
    from mcp.server.fastmcp import FastMCP

    make_client = client_factory or (lambda: Client(ClientConfig.load()))
    server = FastMCP("video-studio")

    @server.tool()
    def create_job(
        topic: str,
        template: str = "bold",
        script: str | None = None,
        voice: str | None = None,
        speed: float | None = None,
        visuals: str | None = None,
        transition: str | None = None,
        effects: bool | None = None,
        webhook_url: str | None = None,
        preset_id: str | None = None,
        brand_kit_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Queue one 9:16 narrated video about `topic`. Returns the job; poll job_status with its id.

        Counts against the account's quota. `script` narrates that text instead of writing one. See list_templates and
        list_voices for valid names. `preset_id` / `brand_kit_id` (see list_presets) fill in the options you leave out.
        `webhook_url` needs a signing secret (POST /v1/webhooks/secret). Reuse an
        `idempotency_key` to retry without making a second video."""
        return make_client().create_job(
            topic,
            idempotency_key=idempotency_key,
            template=template,
            script=script,
            voice=voice,
            speed=speed,
            visuals=visuals,
            transition=transition,
            effects=effects,
            webhook_url=webhook_url,
            preset_id=preset_id,
            brand_kit_id=brand_kit_id,
        )

    @server.tool()
    def job_status(job_id: str) -> dict:
        """One job: status (queued, running, succeeded, failed, cancelled), progress, error and result."""
        return make_client().job(job_id)

    @server.tool()
    def job_files(job_id: str) -> dict:
        """Download links (file name to URL) of a succeeded job. Links expire."""
        return make_client().files(job_id)

    @server.tool()
    def list_presets(kind: str | None = None) -> list:
        """Saved presets (production settings) and brand kits (a client's caption look). `kind` is "preset" or
        "brand_kit". Pass an id to create_job as preset_id or brand_kit_id."""
        return make_client().presets(kind)

    @server.tool()
    def create_preset(kind: str, name: str, config: dict) -> dict:
        """Save a preset (config keys: template, voice, speed, visuals, transition, effects, caption_style,
        caption_font, caption_emoji) or a brand_kit (caption_style, caption_font, caption_emoji, colors
        {primary, accent}, logo_url). Names are unique per kind."""
        return make_client().create_preset(kind, name, config)

    @server.tool()
    def delete_preset(preset_id: str) -> dict:
        """Delete a preset or brand kit. Jobs already made from it keep their values."""
        return make_client().delete_preset(preset_id)

    @server.tool()
    def list_templates() -> list:
        """The video templates this server offers."""
        return make_client().templates()

    @server.tool()
    def list_voices() -> list:
        """The narrator voices this account can use."""
        return make_client().voices()

    return server


def main() -> None:
    try:
        server = build_server()
    except ImportError:
        sys.exit("the MCP server needs the mcp extra: pip install 'video-studio[mcp]'")
    try:
        ClientConfig.load()
    except ClientError as exc:
        sys.exit(str(exc))
    server.run("stdio")


if __name__ == "__main__":
    main()
