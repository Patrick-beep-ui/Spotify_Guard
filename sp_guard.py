"""
Parallel Spotify Guardian
Monitors Spotify, detects currently playing artists, matches them against excluded or exclusive list,
and automatically skips songs.

Supports:
- Dynamic excluded/exclusive artist lists from file
- Real-time commands from terminal:
    mode excluded      -> skip listed artists
    mode exclusive     -> only allow listed artists, skip everything else
    add <artist>
    remove <artist>
    show
    search <song>      -> search and play song automatically
    help
"""

import multiprocessing as mp
import time
import psutil
import ctypes
import win32gui
import win32process
import os
from logger_utils import log_event

# Spotify API
import spotipy
from spotipy.oauth2 import SpotifyOAuth

# --- Config ---
SPOTIFY_PROCESS_NAME = "Spotify.exe"
POLL_INTERVAL_SPOTIFY = 1.0
POLL_INTERVAL_FINDER = 1.0

# --- Artist Files ---
ARTISTS_DIR = "artists"
EXCLUDED_FILE = os.path.join(ARTISTS_DIR, "excluded.txt")
EXCLUSIVE_FILE = os.path.join(ARTISTS_DIR, "exclusive.txt")
FILE_READER_POLL = 2.0

# --- Skipper Constants ---
VK_MEDIA_NEXT_TRACK = 0xB0
KEYEVENTF_KEYUP = 0x0002

# --- Modes ---
MODE_EXCLUDED = "excluded"
MODE_EXCLUSIVE = "exclusive"

# --- Spotify API Client ---
def get_spotify_client():
    return spotipy.Spotify(auth_manager=SpotifyOAuth(
        client_id="",
        client_secret="",
        redirect_uri="",
        scope=""
    ))

# --- Watcher Process ---
def watcher_process(spotify_running_q):
    last_state = None
    print("[watcher] Started watcher")
    while True:
        running = any(
            p.info['name'] and p.info['name'].lower() == SPOTIFY_PROCESS_NAME.lower()
            for p in psutil.process_iter(['name'])
        )
        if running != last_state:
            print(f"[watcher] Spotify running: {running}")
            spotify_running_q.put(running)
            last_state = running
        time.sleep(POLL_INTERVAL_SPOTIFY)

# --- Finder Process ---
def finder_process(artist_q, spotify_running_q):
    print("[finder] Finder started")
    spotify_running = False
    state = {"last_title": None, "last_time": time.time()}

    while True:
        while not spotify_running_q.empty():
            spotify_running = spotify_running_q.get()

        if not spotify_running:
            time.sleep(1)
            continue

        def cb(hwnd, extra):
            if not win32gui.IsWindowVisible(hwnd):
                return
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                if psutil.Process(pid).name().lower() == SPOTIFY_PROCESS_NAME.lower():
                    title = win32gui.GetWindowText(hwnd)
                    if title and title != state["last_title"] and " - " in title:
                        now = time.time()
                        minutes_played = (now - state["last_time"]) / 60.0
                        artist, song = title.split(" - ", 1)
                        print(f"[finder] Detected: {artist} - {song}")
                        artist_q.put({
                            "artist": artist.strip(),
                            "song": song.strip(),
                            "minutes": minutes_played
                        })
                        state["last_title"] = title
                        state["last_time"] = now
            except:
                pass

        win32gui.EnumWindows(cb, None)
        time.sleep(POLL_INTERVAL_FINDER)

# --- File Reader Process ---
def file_reader_process(excluded_update_q, mode_file_q):
    print("[file_reader] File reader started (mode-aware)")
    mode = MODE_EXCLUDED
    current_file = EXCLUDED_FILE
    last_artists = set()
    os.makedirs(ARTISTS_DIR, exist_ok=True)

    while True:
        while not mode_file_q.empty():
            try:
                cmd_type, cmd_val = mode_file_q.get()
                if cmd_type == "mode":
                    mode = cmd_val
                    current_file = EXCLUSIVE_FILE if mode == MODE_EXCLUSIVE else EXCLUDED_FILE
                    last_artists = set()
                    print(f"[file_reader] Switched to file: {current_file}")
            except:
                pass

        try:
            current_artists = set()
            if os.path.exists(current_file):
                with open(current_file, "r", encoding="utf-8") as f:
                    for line in f:
                        name = line.strip()
                        if name:
                            current_artists.add(name.lower())
            if current_artists != last_artists:
                print("[file_reader] Artist file updated:", current_artists)
                excluded_update_q.put(current_artists)
                last_artists = current_artists
        except Exception as e:
            print("[file_reader] Error reading artist file:", e)

        time.sleep(FILE_READER_POLL)

# --- Matcher Process ---
def matcher_process(artist_q, skip_q, excluded_update_q, mode_matcher_q):
    print("[matcher] Matcher started")
    excluded_artists = set()
    mode = MODE_EXCLUDED

    while True:
        while not excluded_update_q.empty():
            try:
                new_set = excluded_update_q.get()
                if isinstance(new_set, set):
                    excluded_artists = new_set
                    print("[matcher] New artist list applied:", excluded_artists)
            except:
                pass

        while not mode_matcher_q.empty():
            try:
                cmd_type, cmd_val = mode_matcher_q.get()
                if cmd_type == "mode":
                    mode = cmd_val
                    print(f"[matcher] Mode switched to: {mode}")
            except:
                pass

        if not artist_q.empty():
            data = artist_q.get()
            artist = data["artist"]
            song = data["song"]
            minutes = data["minutes"]
            artist_norm = artist.lower()

            if mode == MODE_EXCLUDED:
                if any(bad in artist_norm for bad in excluded_artists):
                    print(f"[matcher] Matched excluded artist: {artist}")
                    skip_q.put(data)
                    log_event(mode, "SKIPPED", artist, song, minutes)
                else:
                    log_event(mode, "PLAYED", artist, song, minutes)

            elif mode == MODE_EXCLUSIVE:
                if artist_norm not in excluded_artists:
                    print(f"[matcher] Skipping non-exclusive artist: {artist}")
                    skip_q.put(data)
                    log_event(mode, "SKIPPED", artist, song, minutes)
                else:
                    log_event(mode, "PLAYED", artist, song, minutes)
        else:
            time.sleep(0.1)

# --- Skipper Process ---
def skipper_process(skip_q):
    print("[skipper] Skipper started")
    while True:
        if not skip_q.empty():
            data = skip_q.get()
            artist = data["artist"]
            print(f"[skipper] Skipping song by artist: {artist}")
            ctypes.windll.user32.keybd_event(VK_MEDIA_NEXT_TRACK, 0, 0, 0)
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(VK_MEDIA_NEXT_TRACK, 0, KEYEVENTF_KEYUP, 0)
            print(f"[skipper] Done skipping: {artist}")
        else:
            time.sleep(0.1)

# --- Search Process ---
def search_process(search_q):
    print("[search] Spotify search process started")
    sp = get_spotify_client()
    while True:
        if not search_q.empty():
            query = search_q.get()
            try:
                results = sp.search(q=query, type="track", limit=1)
                if results["tracks"]["items"]:
                    track = results["tracks"]["items"][0]
                    uri = track["uri"]
                    song = track["name"]
                    artist = track["artists"][0]["name"]
                    sp.start_playback(uris=[uri])
                    print(f"[search] ▶ Playing: {artist} - {song}")
                else:
                    print("[search] No results found.")
            except Exception as e:
                print("[search] Spotify API error:", e)
        else:
            time.sleep(0.2)

# --- Main ---
def main():
    mp.set_start_method("spawn")

    artist_q = mp.Queue()
    skip_q = mp.Queue()
    spotify_running_q = mp.Queue()
    excluded_update_q = mp.Queue()
    mode_file_q = mp.Queue()
    mode_matcher_q = mp.Queue()
    search_q = mp.Queue()

    watcher = mp.Process(target=watcher_process, args=(spotify_running_q,))
    finder = mp.Process(target=finder_process, args=(artist_q, spotify_running_q))
    matcher = mp.Process(target=matcher_process, args=(artist_q, skip_q, excluded_update_q, mode_matcher_q))
    skipper = mp.Process(target=skipper_process, args=(skip_q,))
    file_reader = mp.Process(target=file_reader_process, args=(excluded_update_q, mode_file_q))
    searcher = mp.Process(target=search_process, args=(search_q,))

    for p in [watcher, finder, matcher, skipper, file_reader, searcher]:
        p.start()

    print("[command] Command reader started (type 'help')")
    mode = MODE_EXCLUDED

    try:
        while True:
            cmd = input(">> ").strip()

            if cmd.lower() == "help":
                print(
                    "mode excluded\n"
                    "mode exclusive\n"
                    "add <artist>\n"
                    "remove <artist>\n"
                    "show\n"
                    "help"
                )
                continue

            # commands (mode, add, remove, show)
            if cmd.lower() == "show":
                target_file = EXCLUSIVE_FILE if mode == MODE_EXCLUSIVE else EXCLUDED_FILE
                try:
                    with open(target_file, "r", encoding="utf-8") as f:
                        artists = [line.strip() for line in f if line.strip()]
                except:
                    artists = []
                print(f"Current mode: {mode}")
                print(f"Artist list ({target_file}):", artists)
                continue

            if cmd.lower() in ("mode excluded", "mode exclusive"):
                mode = MODE_EXCLUDED if "excluded" in cmd else MODE_EXCLUSIVE
                mode_file_q.put(("mode", mode))
                mode_matcher_q.put(("mode", mode))
                print(f"Mode switched to: {mode}")
                continue

            if cmd.lower().startswith("add "):
                artist_name = cmd[4:].strip()
                if artist_name:
                    target_file = EXCLUSIVE_FILE if mode == MODE_EXCLUSIVE else EXCLUDED_FILE
                    with open(target_file, "a", encoding="utf-8") as f:
                        f.write(artist_name + "\n")
                    print(f"Added '{artist_name}' to {target_file}")
                continue

            if cmd.lower().startswith("remove "):
                artist_name = cmd[7:].strip()
                if artist_name:
                    target_file = EXCLUSIVE_FILE if mode == MODE_EXCLUSIVE else EXCLUDED_FILE
                    try:
                        with open(target_file, "r", encoding="utf-8") as f:
                            artists = [line.strip() for line in f if line.strip()]
                        artists = [a for a in artists if a.lower() != artist_name.lower()]
                        with open(target_file, "w", encoding="utf-8") as f:
                            for a in artists:
                                f.write(a + "\n")
                        print(f"Removed '{artist_name}' from {target_file}")
                    except Exception as e:
                        print("Error removing artist:", e)
                continue

            print("Unknown command. Type 'help'.")

    except KeyboardInterrupt:
        print("[main] Shutting down...")

    for p in [watcher, finder, matcher, skipper, file_reader, searcher]:
        p.terminate()
        p.join()

    print("[main] All processes terminated.")

if __name__ == "__main__":
    main()
