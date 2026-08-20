#!/usr/bin/env python3
"""Bulk remove saved Spotify episodes or clear a Spotify playlist."""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path


AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_URL = "https://api.spotify.com/v1"
LIBRARY_SCOPES = {
    "user-library-read",
    "user-library-modify",
}
PLAYLIST_SCOPES = {
    "playlist-read-private",
    "playlist-modify-private",
    "playlist-modify-public",
}
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8888/callback"
TOKEN_PATH = Path.home() / ".cache" / "spotify_bulk_remove_episodes" / "token.json"


class SpotifyError(RuntimeError):
    pass


class SpotifyHTTPError(SpotifyError):
    def __init__(self, method: str, url: str, status: int, body: str) -> None:
        super().__init__(f"{method} {url} failed: HTTP {status}: {body}")
        self.method = method
        self.url = url
        self.status = status
        self.body = body


class CallbackHTTPServer(http.server.HTTPServer):
    callback_result: dict[str, str]


class CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "error" in query:
            self.server.callback_result["error"] = query["error"][0]
        if "code" in query:
            self.server.callback_result["code"] = query["code"][0]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Spotify authorization complete. You can close this tab.\n")

    def log_message(self, format: str, *args: object) -> None:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bulk remove saved Spotify episodes or clear a Spotify playlist."
    )
    parser.add_argument(
        "--playlist",
        help="playlist URL, URI, ID, or exact name to clear; omit to target saved episodes",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="actually remove items; default is dry-run",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip confirmation prompt when using --delete",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="maximum number of items to process",
    )
    parser.add_argument(
        "--client-id",
        default=os.environ.get("SPOTIFY_CLIENT_ID"),
        help="Spotify app client ID; defaults to SPOTIFY_CLIENT_ID",
    )
    parser.add_argument(
        "--redirect-uri",
        default=os.environ.get("SPOTIFY_REDIRECT_URI", DEFAULT_REDIRECT_URI),
        help=f"OAuth redirect URI; default: {DEFAULT_REDIRECT_URI}",
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        default=TOKEN_PATH,
        help=f"token cache path; default: {TOKEN_PATH}",
    )
    parser.add_argument(
        "--reauth",
        action="store_true",
        help="ignore cached token and run Spotify authorization again",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="print account and token diagnostics",
    )
    return parser.parse_args()


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_pkce_pair() -> tuple[str, str]:
    verifier = b64url(secrets.token_bytes(64))
    challenge = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def request_json(
    method: str,
    url: str,
    *,
    access_token: str | None = None,
    data: dict[str, str] | None = None,
    json_data: dict | None = None,
) -> dict:
    encoded_data = None
    headers = {"Accept": "application/json"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if data is not None:
        encoded_data = urllib.parse.urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if json_data is not None:
        encoded_data = json.dumps(json_data).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=encoded_data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SpotifyHTTPError(method, url, exc.code, body) from exc
    except urllib.error.URLError as exc:
        raise SpotifyError(f"{method} {url} failed: {exc.reason}") from exc

    return json.loads(body) if body else {}


def load_token(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def save_token(path: Path, token: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(token, indent=2), encoding="utf-8")
    path.chmod(0o600)


def with_expiry(token: dict) -> dict:
    token = dict(token)
    token["expires_at"] = int(time.time()) + int(token.get("expires_in", 3600)) - 60
    return token


def refresh_token(client_id: str, refresh: str) -> dict:
    token = request_json(
        "POST",
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": client_id,
        },
    )
    if "refresh_token" not in token:
        token["refresh_token"] = refresh
    return with_expiry(token)


def wait_for_callback(redirect_uri: str) -> str:
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise SpotifyError("automatic callback only supports localhost redirect URIs")

    result: dict[str, str] = {}
    port = parsed.port or 80
    with CallbackHTTPServer((parsed.hostname or "127.0.0.1", port), CallbackHandler) as server:
        server.callback_result = result
        server.handle_request()

    if "error" in result:
        raise SpotifyError(f"authorization failed: {result['error']}")
    if "code" not in result:
        raise SpotifyError("authorization callback did not include a code")
    return result["code"]


def authorize(client_id: str, redirect_uri: str, scopes: set[str]) -> dict:
    verifier, challenge = make_pkce_pair()
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": " ".join(sorted(scopes)),
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
    print("Opening Spotify authorization page...")
    if not webbrowser.open(url):
        print(f"Open this URL manually:\n{url}")
    code = wait_for_callback(redirect_uri)
    token = request_json(
        "POST",
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    return with_expiry(token)


def has_required_scopes(token: dict, scopes: set[str]) -> bool:
    return scopes.issubset(set(token.get("scope", "").split()))


def get_token(
    client_id: str | None,
    redirect_uri: str,
    token_file: Path,
    reauth: bool,
    scopes: set[str],
) -> dict:
    token = None if reauth else load_token(token_file)
    if token and token.get("expires_at", 0) > time.time() and has_required_scopes(token, scopes):
        return token
    if not client_id:
        raise SpotifyError(
            "Set SPOTIFY_CLIENT_ID or pass --client-id to authorize, refresh, or add scopes."
        )
    if token and token.get("refresh_token") and has_required_scopes(token, scopes):
        token = refresh_token(client_id, token["refresh_token"])
    else:
        token = authorize(client_id, redirect_uri, scopes)
    save_token(token_file, token)
    return token


def print_debug_info(access_token: str, token: dict) -> None:
    profile = request_json("GET", f"{API_URL}/me", access_token=access_token)
    print("Spotify account:")
    print(f"- id: {profile.get('id', 'unknown')}")
    print(f"- display_name: {profile.get('display_name', 'unknown')}")
    print(f"- product: {profile.get('product', 'unknown')}")
    print(f"- country: {profile.get('country', 'unknown')}")
    if token.get("scope"):
        print(f"Token scopes: {token['scope']}")


def fetch_saved_episodes(access_token: str, limit: int | None) -> tuple[list[dict], int | None, int]:
    episodes: list[dict] = []
    api_total = None
    skipped = 0
    next_url = f"{API_URL}/me/episodes?limit=50"
    while next_url:
        page = request_json("GET", next_url, access_token=access_token)
        if api_total is None:
            api_total = page.get("total")
        for item in page.get("items", []):
            episode = item.get("episode")
            if episode and episode.get("id"):
                episodes.append(episode)
                if limit is not None and len(episodes) >= limit:
                    return episodes, api_total, skipped
            else:
                skipped += 1
        next_url = page.get("next")
    return episodes, api_total, skipped


def parse_playlist_id(value: str) -> str:
    value = value.strip()
    if value.startswith("spotify:playlist:"):
        return value.split(":", 2)[2]
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme and parsed.netloc:
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] == "playlist":
            return parts[1]
        raise SpotifyError(f"Could not parse playlist ID from URL: {value}")
    return value


def looks_like_playlist_id(value: str) -> bool:
    return all(char.isalnum() for char in value) and 16 <= len(value) <= 64


def resolve_playlist_id(access_token: str, value: str) -> str:
    parsed = parse_playlist_id(value)
    if parsed != value.strip() or looks_like_playlist_id(parsed):
        return parsed

    matches: list[dict] = []
    next_url = f"{API_URL}/me/playlists?limit=50"
    while next_url:
        page = request_json("GET", next_url, access_token=access_token)
        for playlist in page.get("items", []):
            if playlist.get("name", "").casefold() == value.strip().casefold():
                matches.append(playlist)
        next_url = page.get("next")

    if not matches:
        raise SpotifyError(
            f"No playlist named '{value}' found. Use the playlist URL, URI, or exact playlist name."
        )
    if len(matches) > 1:
        names = ", ".join(playlist.get("id", "unknown") for playlist in matches)
        raise SpotifyError(f"Multiple playlists named '{value}' found. Use one of these IDs: {names}")
    return matches[0]["id"]


def fetch_playlist_items(access_token: str, playlist: str, limit: int | None) -> tuple[dict, list[dict]]:
    playlist_id = resolve_playlist_id(access_token, playlist)
    info = request_json(
        "GET",
        f"{API_URL}/playlists/{playlist_id}?fields=id,name,owner.display_name,tracks.total",
        access_token=access_token,
    )
    items: list[dict] = []
    fields = "items(track(name,type,uri,artists(name),show(name))),next,total"
    next_url = (
        f"{API_URL}/playlists/{playlist_id}/items?"
        f"{urllib.parse.urlencode({'limit': 100, 'additional_types': 'track,episode', 'fields': fields})}"
    )
    while next_url:
        page = request_json("GET", next_url, access_token=access_token)
        for item in page.get("items", []):
            track = item.get("track")
            if track and track.get("uri"):
                items.append(track)
                if limit is not None and len(items) >= limit:
                    return info, items
        next_url = page.get("next")
    return info, items


def chunks(items: list[dict], size: int) -> list[list[dict]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def remove_saved_episodes(access_token: str, episodes: list[dict]) -> None:
    removed = 0
    failed = 0
    for batch in chunks(episodes, 40):
        uris = [episode.get("uri") or f"spotify:episode:{episode['id']}" for episode in batch]
        url = f"{API_URL}/me/library?{urllib.parse.urlencode({'uris': ','.join(uris)})}"
        try:
            request_json("DELETE", url, access_token=access_token)
            removed += len(batch)
            print(f"Removed {len(batch)} episodes")
            continue
        except SpotifyHTTPError as exc:
            if exc.status != 403:
                raise
            print("Batch delete was forbidden; trying episodes one at a time...")

        for episode in batch:
            uri = episode.get("uri") or f"spotify:episode:{episode['id']}"
            url = f"{API_URL}/me/library?{urllib.parse.urlencode({'uris': uri})}"
            try:
                request_json("DELETE", url, access_token=access_token)
                removed += 1
                print(f"Removed: {describe(episode)}")
            except SpotifyHTTPError as exc:
                if exc.status != 403:
                    raise
                failed += 1
                print(f"Forbidden: {describe(episode)} [{episode['id']}]", file=sys.stderr)
    if failed:
        raise SpotifyError(f"Removed {removed}; Spotify forbade deleting {failed} episodes.")


def remove_playlist_items(access_token: str, playlist: str, items: list[dict]) -> None:
    playlist_id = resolve_playlist_id(access_token, playlist)
    for batch in chunks(items, 100):
        request_json(
            "DELETE",
            f"{API_URL}/playlists/{playlist_id}/tracks",
            access_token=access_token,
            json_data={"tracks": [{"uri": item["uri"]} for item in batch]},
        )
        print(f"Removed {len(batch)} playlist items")


def describe(episode: dict) -> str:
    show = (episode.get("show") or {}).get("name") or "Unknown show"
    return f"{episode.get('name', 'Untitled')} - {show}"


def describe_playlist_item(item: dict) -> str:
    if item.get("type") == "episode":
        show = (item.get("show") or {}).get("name") or "Unknown show"
        return f"{item.get('name', 'Untitled')} - {show}"
    artists = ", ".join(artist.get("name", "Unknown artist") for artist in item.get("artists", []))
    return f"{item.get('name', 'Untitled')} - {artists or 'Unknown artist'}"


def main() -> int:
    args = parse_args()

    try:
        scopes = LIBRARY_SCOPES | (PLAYLIST_SCOPES if args.playlist else set())
        token = get_token(args.client_id, args.redirect_uri, args.token_file, args.reauth, scopes)
        access_token = token["access_token"]
        if args.debug:
            print_debug_info(access_token, token)

        if args.playlist:
            playlist_info, items = fetch_playlist_items(access_token, args.playlist, args.limit)
            playlist_name = playlist_info.get("name", "Unknown playlist")
            total = (playlist_info.get("tracks") or {}).get("total")
            if not items:
                print(f"No removable items found in playlist: {playlist_name}")
                return 0

            print(f"Found {len(items)} playlist items in: {playlist_name}")
            if total is not None and total != len(items):
                print(f"Spotify API reported {total} total playlist entries.")
            for item in items:
                print(f"- {describe_playlist_item(item)}")

            if not args.delete:
                print("Dry run only. Re-run with --delete to remove these playlist items.")
                return 0

            if not args.yes:
                answer = input(f"Remove {len(items)} items from playlist '{playlist_name}'? [y/N] ")
                if answer.strip().lower() not in {"y", "yes"}:
                    print("Cancelled.")
                    return 1

            remove_playlist_items(access_token, args.playlist, items)
            print("Finished.")
            return 0

        episodes, api_total, skipped = fetch_saved_episodes(access_token, args.limit)
        if not episodes:
            total = f" API reported {api_total}." if api_total is not None else ""
            print(f"No removable saved episodes found.{total}")
            return 0

        print(f"Found {len(episodes)} saved episodes:")
        if api_total is not None and api_total != len(episodes):
            print(f"Spotify API reported {api_total} total saved episode entries.")
        if skipped:
            print(f"Skipped {skipped} entries without a removable episode ID.")
        for episode in episodes:
            print(f"- {describe(episode)}")

        if not args.delete:
            print("Dry run only. Re-run with --delete to remove these episodes.")
            return 0

        if not args.yes:
            answer = input(f"Remove {len(episodes)} saved episodes from Spotify? [y/N] ")
            if answer.strip().lower() not in {"y", "yes"}:
                print("Cancelled.")
                return 1

        remove_saved_episodes(access_token, episodes)
        print("Finished.")
        return 0
    except SpotifyError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
