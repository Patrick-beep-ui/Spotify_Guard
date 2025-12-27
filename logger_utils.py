import os
from datetime import datetime

LOG_DIR = "logs"

def ensure_log_dir():
    if not os.path.exists(LOG_DIR):
        os.makedirs(LOG_DIR)

def log_event(mode, event_type, artist, song, minutes):
    """
    event_type: SKIPPED | PLAYED
    """
    ensure_log_dir()

    filename = f"{LOG_DIR}/{mode}.log"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    line = f"[{timestamp}] {event_type} | Artist: {artist} | Song: {song} | Minutes: {minutes:.2f}\n"

    with open(filename, "a", encoding="utf-8") as f:
        f.write(line)
