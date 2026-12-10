import os

from .client import HubClient
from pathlib import Path

from .server import GatewayState, GatewayTools, build_server, default_state_path


def main() -> None:
    client = HubClient(os.environ.get("COLLAB_HUB_URL", "http://127.0.0.1:8080"),
                       api_key=os.environ.get("COLLAB_API_KEY"))
    tools = GatewayTools(client, GatewayState(default_state_path()),
                         os.environ.get("COLLAB_LABEL", "agent"),
                         sessions_dir=os.environ.get("COLLAB_SESSIONS_DIR")
                         or str(Path.home() / ".collab" / "sessions"),
                         workspace=os.environ.get("COLLAB_WORKSPACE") or os.getcwd())
    build_server(tools).run(transport="stdio")


if __name__ == "__main__":
    main()
