"""Start the Streamlit interface on the local machine."""

import os
import sys
from pathlib import Path

from .schedules import start_scheduler
from .settings import data_home


def main() -> int:
    from streamlit.web import cli

    script = Path(__file__).with_name("web.py")
    sys.argv = ["streamlit", "run", str(script), "--server.address", "localhost"]
    if "PLAYLIST_DOWNLOADER_PORT" in os.environ:
        sys.argv.extend(("--server.port", os.environ["PLAYLIST_DOWNLOADER_PORT"]))
    scheduler = start_scheduler(data_home())
    try:
        return cli.main()
    finally:
        scheduler.set()
