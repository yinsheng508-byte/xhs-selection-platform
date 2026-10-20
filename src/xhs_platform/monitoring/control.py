"""Explicit operational hold; no UI approval flow and no reset of platform risk."""

import argparse
import json

from xhs_platform.core.config import load_settings
from xhs_platform.monitoring.access_state import AccessState


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("hold", "resume", "status"))
    args = parser.parse_args()
    state = AccessState(load_settings().monitor_access_state)
    if args.action != "status":
        state.hold(args.action == "hold")
    print(json.dumps(state.outcome() or {"status": "ready"}))


if __name__ == "__main__":
    main()
