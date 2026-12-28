#!/usr/bin/env python3
"""Record Spotify, one FLAC per song with cover. Starts on play, skips songs you have, ends when a song comes around again."""
import argparse
import os
import select
import shutil
import subprocess
import tempfile
import time
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

RATE, CHANNELS, WIDTH = 48000, 2, 2
FRAME = CHANNELS * WIDTH  # bytes per sample frame
BUS_PREFIX = "org.mpris.MediaPlayer2."
PATH = "/org/mpris/MediaPlayer2"
IFACE = "org.mpris.MediaPlayer2.Player"


@dataclass
class Song:
    track: str
    name: str
    length: float  # seconds
    pos: float     # seconds
    playing: bool
    title: str = ""
    artist: str = ""
    album: str = ""
    art: str = ""  # cover URL


def safe_name(text):
    text = "".join("_" if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in text)
    return text.encode()[:200].decode(errors="ignore").strip(" .") or "Unknown"


def free_path(folder, name):
    """Never overwrite: add (2), (3) and so on."""
    stem, n = name, 2
    while any((folder / f"{stem}{ext}").exists() for ext in (".wav", ".flac")):
        stem, n = f"{name} ({n})", n + 1
    return folder / f"{stem}.wav"


def have_full(folder, song):
    """True if the folder holds a full (not partial) recording of this song."""
    name = safe_name(song.name)
    return bool(song.title) and any(
        (folder / f"{name}{ext}").exists() for ext in (".flac", ".wav"))


def to_flac(wav, song):
    """Turn the WAV into a FLAC with cover and tags. Keep the WAV if that fails."""
    flac = wav.with_suffix(".flac")
    try:
        with tempfile.NamedTemporaryFile(suffix=".jpg") as img:
            if song.art:
                try:
                    with urllib.request.urlopen(song.art, timeout=10) as reply:
                        img.write(reply.read())
                    img.flush()
                except Exception as e:  # a missing cover must not stop the save
                    print(f"No cover for {flac.name}: {e}")
                    img.seek(0)
                    img.truncate()
            base = ["ffmpeg", "-loglevel", "error", "-nostdin", "-y", "-i", str(wav)]
            tags = ["-c:a", "flac",
                    "-metadata", f"title={song.title}",
                    "-metadata", f"artist={song.artist}",
                    "-metadata", f"album={song.album}"]
            cover = ["-i", img.name, "-map", "0:a", "-map", "1:v", "-c:v", "copy",
                     "-disposition:v", "attached_pic",
                     "-metadata:s:v", "comment=Cover (front)"]
            tries = [cover, []] if img.tell() else [[]]  # bad image: save without it
            for extra in tries:
                done = subprocess.run(base + extra + tags + [str(flac)],
                                      start_new_session=True)  # survive Ctrl+C
                if done.returncode == 0:
                    wav.unlink()
                    note = "" if extra else " (no cover)"
                    print(f"DONE  {flac.name}{note}")
                    return
        flac.unlink(missing_ok=True)
        print(f"ffmpeg failed. Kept {wav.name}")
    except Exception as e:
        print(f"Kept {wav.name}: {e}")


class SongFile:
    def __init__(self, folder, song, pool):
        self.folder, self.song, self.pool = folder, song, pool
        self.tmp = folder / f"_recording_{time.time_ns()}.wav"
        self.wav = wave.open(str(self.tmp), "wb")
        self.wav.setnchannels(CHANNELS)
        self.wav.setsampwidth(WIDTH)
        self.wav.setframerate(RATE)
        print(f"REC   {song.name}")

    def seconds(self):
        return self.wav.tell() / RATE

    def full(self):
        return self.song.length > 0 and self.seconds() >= self.song.length - 3

    def close(self):
        """Save the file. True if it holds the full song."""
        seconds, full = self.seconds(), self.full()
        self.wav.close()
        if seconds < 2:  # quick skip, nothing worth keeping
            self.tmp.unlink()
            return False
        name = safe_name(self.song.name) + ("" if full else " (partial)")
        path = free_path(self.folder, name)
        self.tmp.rename(path)
        print(f"SAVED {path.name} ({seconds:.0f} s)")
        self.pool.submit(to_flac, path, self.song)  # recording goes on meanwhile
        return full


class Recorder:
    """Captures PC audio and splits it by song."""

    def __init__(self, folder, delay, skip):
        self.folder, self.delay, self.skip = folder, delay, skip
        self.file = None
        self.pool = ThreadPoolExecutor(max_workers=1)  # makes the FLAC files
        self.done = set()  # tracks saved in full
        self.skipped = set()  # tracks skipped because we have them
        self.skipping = None  # skipped track Spotify still reports
        self.pending = None  # (time to cut, next song)
        self.held = None  # audio set aside while we confirm a repeat
        self.playing = False
        self.idle_since = None
        self.last_pos = 0.0
        self.rest = b""
        self.proc = subprocess.Popen(
            ["parec", "--device=@DEFAULT_MONITOR@", "--format=s16le",
             f"--rate={RATE}", f"--channels={CHANNELS}", "--latency-msec=20"],
            stdout=subprocess.PIPE,
            start_new_session=True)  # Ctrl+C must not kill it first

    def pump(self):
        """Move audio into the song file. False if parec died."""
        data = os.read(self.proc.stdout.fileno(), 65536)
        if not data:
            return False
        data = self.rest + data
        cut = len(data) - len(data) % FRAME
        self.rest = data[cut:]
        if self.playing:  # silence and pauses stay out
            if self.held is not None:
                self.held += data[:cut]
            elif self.file:
                self.file.wav.writeframes(data[:cut])
        return True

    def drain(self):
        while select.select([self.proc.stdout], [], [], 0)[0]:
            if not self.pump():
                break

    def save(self):
        if self.file:
            if self.file.close():
                self.done.add(self.file.song.track)
            self.file = None

    def update(self, song):
        """Take the latest Spotify state and plan a cut if the song changed."""
        ad = song is not None and ("/ad/" in song.track or ":ad:" in song.track)
        playing = song is not None and bool(song.track) and song.playing and not ad
        if self.playing and not playing:
            self.drain()  # keep the last bit before the pause
        self.playing = playing
        if not playing:
            if self.held is not None:  # ad or pause: repeat not confirmed
                self.file.wav.writeframes(self.held)
                self.pending = self.held = None
            if song is not None and not ad:
                self.save_if_stopped(song)
            return
        self.idle_since = None
        if song.track == self.skipping:
            return  # Spotify has not moved on yet
        self.skipping = None

        if self.pending:
            target = self.pending[1]
        else:
            target = self.file.song if self.file else None
        if target is None or song.track != target.track:
            wait = self.delay if self.file else 0
            self.pending = (time.monotonic() + wait, song)
        elif (not self.pending and self.file.full()
              and song.pos < self.last_pos - 2):
            # Same song jumped back to the start. Wait 0.5 s to be sure.
            self.pending = (time.monotonic() + 0.5, song)
            self.held = bytearray()
        if self.held is None:
            self.last_pos = song.pos

    def save_if_stopped(self, song):
        """Repeat off: save the last song once Spotify stops after it."""
        if not self.file:
            return
        self.idle_since = self.idle_since or time.monotonic()
        moved = song.track != self.file.song.track or song.pos < 1
        if moved and self.file.full() and time.monotonic() - self.idle_since > 2:
            self.save()

    def cut_if_due(self):
        """Switch files when due. True if a song from this run came around again."""
        if not self.pending or time.monotonic() < self.pending[0]:
            return False
        song = self.pending[1]
        self.drain()
        self.pending = None
        self.save()
        if song.track in self.done or song.track in self.skipped:
            return True
        if have_full(self.folder, song):
            print(f"SKIP  {song.name}")
            self.skipped.add(song.track)
            self.skipping = song.track
            self.skip()
            return False
        self.file = SongFile(self.folder, song, self.pool)
        if self.held:
            self.file.wav.writeframes(self.held)
        self.held = None
        return False

    def close(self):
        self.drain()
        self.save()
        self.proc.terminate()
        self.proc.wait()
        self.proc.stdout.close()
        self.pool.shutdown(wait=True)  # finish the last files


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="~/Recordings", help="folder for the files")
    ap.add_argument("--delay", type=float, default=0, help="ms to cut later than Spotify reports")
    ap.add_argument("--player", default="spotify", help="MPRIS player name")
    args = ap.parse_args()
    missing = [tool for tool in ("ffmpeg", "parec") if not shutil.which(tool)]
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        missing.append("PyGObject")
    if missing:
        ap.error(f"missing {', '.join(missing)}. Run: sh install.sh "
                 "(with pyenv or conda, start this with /usr/bin/python3)")

    folder = Path(args.out).expanduser()
    folder.mkdir(parents=True, exist_ok=True)

    # --- Spotify ---
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    player = None

    def call(dest, path, iface, method, params):
        return bus.call_sync(dest, path, iface, method, params, None,
                             Gio.DBusCallFlags.NONE, 500, None).unpack()

    def read_song():
        nonlocal player
        try:
            if player is None:
                names = call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                             "org.freedesktop.DBus", "ListNames", None)[0]
                player = next((n for n in names if n.startswith(BUS_PREFIX)
                               and args.player in n[len(BUS_PREFIX):]), None)
                if player is None:
                    return None
            props = call(player, PATH, "org.freedesktop.DBus.Properties", "GetAll",
                         GLib.Variant("(s)", (IFACE,)))[0]
        except GLib.Error:
            player = None
            return None
        meta = props.get("Metadata", {})
        artist = ", ".join(meta.get("xesam:artist", []))
        title = meta.get("xesam:title", "")
        return Song(
            track=str(meta.get("mpris:trackid", "")),
            name=f"{artist} - {title}" if artist else title,
            length=meta.get("mpris:length", 0) / 1e6,
            pos=props.get("Position", 0) / 1e6,
            playing=props.get("PlaybackStatus") == "Playing",
            title=title,
            artist=artist,
            album=meta.get("xesam:album", ""),
            # old Spotify versions report a dead image host
            art=meta.get("mpris:artUrl", "").replace(
                "https://open.spotify.com/image/", "https://i.scdn.co/image/"),
        )

    def skip():
        try:
            call(player, PATH, IFACE, "Next", None)
        except GLib.Error as e:
            print(f"Could not skip: {e.message}")

    # --- Main loop ---
    rec = Recorder(folder, args.delay / 1000, skip)
    next_poll = 0.0
    print("Waiting for Spotify to play. Ctrl+C to quit.")
    try:
        while True:
            if time.monotonic() >= next_poll:
                rec.update(read_song())
                next_poll = time.monotonic() + 0.02
            if rec.cut_if_due():
                print("That song again. Done.")
                break
            if select.select([rec.proc.stdout], [], [], 0.02)[0] and not rec.pump():
                print("parec stopped. Check your audio server.")
                break
    except KeyboardInterrupt:
        pass
    finally:
        rec.close()
    print(f"Full songs saved: {len(rec.done)}. Skipped: {len(rec.skipped)}. Folder: {folder}")


if __name__ == "__main__":
    main()
