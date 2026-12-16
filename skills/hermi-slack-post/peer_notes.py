"""Read a bounded list of unverified coordination notes through existing Slack checks."""

import contextlib
import io
import json
import logging
import sys
from pathlib import Path

from hermes_cli.config import get_hermes_home
from ops import Ops, require


def main():
    logging.disable(logging.CRITICAL)
    from gateway.config import Platform, load_gateway_config
    from hermes_cli.env_loader import load_hermes_dotenv

    with contextlib.redirect_stderr(io.StringIO()):
        load_hermes_dotenv()
        cfg = load_gateway_config().platforms[Platform.SLACK]
    require(len(sys.argv) == 2, "One approved channel is required.")
    x = Ops(cfg, {"channel": sys.argv[1], "action": "peer_notes"})
    require(x.show, "Use the relevant channel or an authenticated operator DM.")
    path = Path(get_hermes_home()) / "slack-peer-state" / x.ch / "notes.json"
    notes = json.loads(path.read_text()) if path.exists() else []
    print(json.dumps({"unverified_peer_claims": notes[-40:]}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Peer notes unavailable.") from None
