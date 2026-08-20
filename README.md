# Spotify Bulk Remove

Remove saved podcast episodes from Spotify's **Your Episodes** library, or clear a Spotify playlist in bulk.

## Setup

1. Create an app at <https://developer.spotify.com/dashboard>.
2. Add this redirect URI to the app settings:

```text
http://127.0.0.1:8888/callback
```

3. Export your client ID:

```bash
export SPOTIFY_CLIENT_ID="your_client_id_here"
```

## Usage

Preview everything that would be removed:

```bash
python3 spotify_bulk_remove_episodes.py
```

Remove all saved episodes after a confirmation prompt:

```bash
python3 spotify_bulk_remove_episodes.py --delete
```

Remove only the first 25 saved episodes:

```bash
python3 spotify_bulk_remove_episodes.py --limit 25 --delete
```

Skip the confirmation prompt:

```bash
python3 spotify_bulk_remove_episodes.py --delete --yes
```

Force a fresh Spotify authorization if deleting fails because of missing permissions:

```bash
python3 spotify_bulk_remove_episodes.py --reauth --delete
```

Preview items in a playlist:

```bash
python3 spotify_bulk_remove_episodes.py --playlist "https://open.spotify.com/playlist/PLAYLIST_ID"
```

Remove all items from a playlist:

```bash
python3 spotify_bulk_remove_episodes.py --playlist "https://open.spotify.com/playlist/PLAYLIST_ID" --delete
```

Note: for clearing local downloaded data/storage on a device, this is only useful for playlists that have been downloaded on that device. Non-downloaded playlists have no local download data to clear. Spotify may require a refresh or restart before local downloads disappear.

The `--playlist` value can be a Spotify playlist URL, URI, raw playlist ID, or exact playlist name.

For playlist names with spaces, quote the name:

```bash
python3 spotify_bulk_remove_episodes.py --playlist "Speaker test"
```

If playlist deletion needs new permissions, force a fresh authorization:

```bash
python3 spotify_bulk_remove_episodes.py --reauth --playlist "PLAYLIST_ID" --delete
```

The script stores an OAuth token at `~/.cache/spotify_bulk_remove_episodes/token.json` with file mode `600`.
