"""Jellyfin scan requests and diagnostic indexing checks."""

import os
import time
from urllib.parse import urlsplit

import requests

from .media import check_cancel


class Jellyfin:
    def __init__(self, base: str):
        parsed = urlsplit(base)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or (
            parsed.username or parsed.password or parsed.query or parsed.fragment
        ):
            raise ValueError("Set the Jellyfin server URL (for example, http://localhost:8096).")
        token = os.environ.get("JELLYFIN_API_KEY", "").strip()
        if not token:
            raise ValueError("Set JELLYFIN_API_KEY before enabling publication.")
        self.base = base.rstrip("/")
        self.headers = {"X-Emby-Token": token}

    def request(self, method: str, path: str, timeout: int = 20, **options) -> requests.Response:
        response = requests.request(
            method, self.base + path, headers=self.headers, timeout=(5, timeout), allow_redirects=False,
            **options,
        )
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"Jellyfin {method} {path} returned HTTP {response.status_code}.")
        return response

    def scan(self) -> None:
        self.request("POST", "/Library/Refresh", timeout=60)

    def wait_for_album(self, album: str, titles: set[str], cancel, timeout: int = 90) -> None:
        deadline = time.monotonic() + timeout
        while True:
            check_cancel(cancel)
            albums = self.request("GET", "/Items", params={
                "Recursive": "true", "IncludeItemTypes": "MusicAlbum", "SearchTerm": album,
            }).json()["Items"]
            matching = [item for item in albums if item["Name"] == album]
            if not titles and not matching:
                return
            if titles and len(matching) == 1:
                tracks = self.request("GET", "/Items", params={
                    "ParentId": matching[0]["Id"], "Recursive": "true", "IncludeItemTypes": "Audio",
                }).json()["Items"]
                if {item["Name"] for item in tracks} == titles and len(tracks) == len(titles):
                    return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Jellyfin did not show the expected index state for {album}.")
            cancel.wait(2)
