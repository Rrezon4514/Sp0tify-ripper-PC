#!/usr/bin/env python3
"""Record Spotify, one FLAC per song with cover, and number songs in Exportify CSV order.

record                      python3 record.py
record, number on Ctrl+C    python3 record.py --csv playlist.csv
number only                 python3 record.py --csv playlist.csv --number-only
restore names               python3 record.py --undo
record library / new songs  python3 record.py --update [export.zip or .csv]
                            (from exportify.net, a free account works)
"""
import argparse
import csv
import io
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import uuid
import wave
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

RATE, CHANNELS, WIDTH = 48000, 2, 2
FRAME = CHANNELS * WIDTH  # bytes per sample frame
BUS_PREFIX = "org.mpris.MediaPlayer2."
PATH = "/org/mpris/MediaPlayer2"
IFACE = "org.mpris.MediaPlayer2.Player"
AUDIO = {".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".aac", ".wma", ".aiff"}
LOG_NAME = "rename_log.json"
OUR_PREFIX = re.compile(r"^\d+\. ")
NOISE = re.compile(
    r"[\(\[][^\)\]]*\b(official|video|audio|lyrics?|visuali[sz]er|feat|ft|with)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)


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


def unnumbered(name):
    """The name without the "001. " in front."""
    return OUR_PREFIX.sub("", name)


def free_path(folder, name):
    """Never overwrite: add (2), (3) and so on. Numbered files count too."""
    taken = {unnumbered(f.name) for f in folder.iterdir()}
    stem, i = name, 2
    while any(unnumbered(f"{stem}{ext}") in taken for ext in (".wav", ".flac")):
        stem, i = f"{name} ({i})", i + 1
    return folder / f"{stem}.wav"


def read_tags(path):
    """Title and artist tags of an audio file."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream_tags=title,artist:format_tags=title,artist", "-of", "json", str(path)],
        capture_output=True, text=True, start_new_session=True).stdout
    data = json.loads(out or "{}")
    tags = {}
    for part in [*data.get("streams", []), data.get("format", {})]:
        tags.update({k.lower(): v for k, v in part.get("tags", {}).items()})
    return tags


def have_full(folder, song):
    """The full (not partial) recording of this song in the folder, or None."""
    if not song.title:
        return None
    title = unnumbered(safe_name(song.title))
    pattern = re.compile(re.escape(title) + r"( \(\d+\))?\.flac")
    old = unnumbered(safe_name(f"{song.artist} - {song.title}"))  # older versions
    for f in folder.iterdir():
        name = unnumbered(f.name)
        if song.artist and name in (f"{old}.flac", f"{old}.wav"):
            return f
        # another artist can use the same title, so check the tag
        if pattern.fullmatch(name) and (
                read_tags(f).get("artist", "").strip() == song.artist.strip()):
            return f
    return None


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
        name = safe_name(self.song.title) + ("" if full else " (partial)")
        path = free_path(self.folder, name)
        self.tmp.rename(path)
        self.path = path
        print(f"SAVED {path.name} ({seconds:.0f} s)")
        self.pool.submit(to_flac, path, self.song)  # recording goes on meanwhile
        return full


    def discard(self):
        self.wav.close()
        self.tmp.unlink(missing_ok=True)


def start_parec():
    return subprocess.Popen(
        ["parec", "--device=@DEFAULT_MONITOR@", "--format=s16le",
         f"--rate={RATE}", f"--channels={CHANNELS}", "--latency-msec=20"],
        stdout=subprocess.PIPE,
        start_new_session=True)  # Ctrl+C must not kill it first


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
        self.proc = start_parec()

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
        """Switch files when due. Skip songs you already have."""
        if not self.pending or time.monotonic() < self.pending[0]:
            return
        song = self.pending[1]
        self.drain()
        self.pending = None
        self.save()
        if song.track in self.done or have_full(self.folder, song):
            print(f"SKIP  {song.name}")
            if song.track not in self.done:
                self.skipped.add(song.track)
            self.skipping = song.track
            self.held = None  # drop the replayed audio
            self.skip()
            return
        self.file = SongFile(self.folder, song, self.pool)
        if self.held:
            self.file.wav.writeframes(self.held)
        self.held = None

    def close(self):
        self.drain()
        self.save()
        self.proc.terminate()
        self.proc.wait()
        self.proc.stdout.close()
        self.pool.shutdown(wait=True)  # finish the last files


def norm(text):
    """Reduce a name to bare letters and digits for comparing."""
    cleaned = unicodedata.normalize("NFKD", NOISE.sub(" ", text).casefold())
    return "".join(c for c in cleaned if c.isalnum()) or text.strip().casefold()


def variants(name):
    """The full name, plus a lower-scored version without '(...)' or ' - ...'."""
    full = norm(name)
    short = norm(re.split(r" - |\(|\[", name)[0])
    result = [(full, 1.0)] if full else []
    if short and short != full:
        result.append((short, 0.9))
    return result


def load_tracks(csv_files):
    tracks, seen = [], set()
    for path in csv_files:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if "Track Name" not in (reader.fieldnames or []):
                sys.exit(f"{path} has no 'Track Name' column. Is it an Exportify CSV?")
            for row in reader:
                title = (row.get("Track Name") or "").strip()
                artists = row.get("Artist Name(s)") or row.get("Artist Name") or ""
                uid = row.get("Track URI") or (title, artists)
                if title and uid not in seen:
                    seen.add(uid)
                    tracks.append({
                        "title": title,
                        "artists": [norm(a) for a in re.split(r"[;,]", artists) if len(norm(a)) > 1],
                        "names": variants(title),
                    })
    return tracks  # same order as in the CSV


def file_info(path):
    stem = OUR_PREFIX.sub("", path.stem).replace("_", " ")
    tags = read_tags(path)
    tag_title, tag_artist = tags.get("title", ""), tags.get("artist", "")
    parts = re.split(r" [-–—] ", stem)
    candidates = [stem, tag_title, " - ".join(parts[1:]),
                  re.sub(r"^\d{1,3}\s*[._-]\s*", "", stem), *parts]
    names = {pair for c in candidates if c for pair in variants(c)}
    return {"path": path, "names": names, "artist_text": norm(tag_artist) + "|" + norm(stem)}


def similarity(a, b):
    if a == b:
        return 1.0
    matcher = SequenceMatcher(None, a, b)
    if matcher.real_quick_ratio() < 0.75 or matcher.quick_ratio() < 0.75:
        return 0.0
    return matcher.ratio()


def match(tracks, files):
    """Pair each track with at most one file, best matches first."""
    pairs = []
    for i, track in enumerate(tracks):
        for j, info in enumerate(files):
            title = max((similarity(t, f) * tw * fw
                         for t, tw in track["names"] for f, fw in info["names"]), default=0)
            artist = any(a in info["artist_text"] for a in track["artists"])
            if title >= (0.75 if artist else 0.9):
                pairs.append((title + 0.2 * artist, title, i, j))
    result, used = {}, set()
    for _, title, i, j in sorted(pairs, key=lambda p: -p[0]):
        if i not in result and j not in used:
            result[i] = (j, title)
            used.add(j)
    return result


def rename_all(pairs):
    """Rename via temporary names so files can't overwrite each other."""
    sources = {old for old, _ in pairs}
    if len({new for _, new in pairs}) < len(pairs):
        sys.exit("Stopped, nothing renamed: two files would get the same name.")
    for _, new in pairs:
        if new.exists() and new not in sources:
            sys.exit(f"Stopped, nothing renamed: '{new.name}' already exists.")
    temps = [(old, old.with_name(f"tmp-{uuid.uuid4().hex}{old.suffix}"), new) for old, new in pairs]
    steps = [(old, tmp) for old, tmp, _ in temps] + [(tmp, new) for _, tmp, new in temps]
    done = []
    try:
        for src, dst in steps:
            src.rename(dst)
            done.append((src, dst))
    except OSError as error:
        for src, dst in reversed(done):
            dst.rename(src)
        sys.exit(f"Rename failed, everything was put back. Is a song open in a player?\n{error}")


def undo(folder):
    log_file = folder / LOG_NAME
    if not log_file.exists():
        sys.exit("Nothing to undo in this folder.")
    log = json.loads(log_file.read_text(encoding="utf-8"))
    pairs = [(folder / new, folder / old) for new, old in log.items() if (folder / new).exists()]
    rename_all(pairs)
    log_file.unlink()
    print(f"Restored {len(pairs)} file names.")


def ask(prompt):
    return input(prompt).strip().strip("\"'")


def number_songs(folder, csv_files, no_zeros):
    tracks = load_tracks(csv_files)
    files = [file_info(p) for p in sorted(folder.iterdir())
             if p.is_file() and p.suffix.lower() in AUDIO and not p.name.startswith((".", "tmp-", "_recording_"))
             and "(partial)" not in p.name]
    matches = match(tracks, files)
    if not matches:
        sys.exit("No songs in the folder matched the CSV.")

    width = 1 if no_zeros else len(str(len(matches)))
    pairs = []
    for number, i in enumerate(sorted(matches), start=1):
        j, confidence = matches[i]
        old = files[j]["path"]
        new = old.with_name(f"{number:0{width}d}. {OUR_PREFIX.sub('', old.stem)}{old.suffix}")
        pairs.append((old, new))
        warning = "   <-- CHECK THIS MATCH" if confidence < 0.95 else ""
        print(f"{new.name}\n      was: {old.name}   (Spotify: {tracks[i]['title']}){warning}")

    matched_files = {j for j, _ in matches.values()}
    unmatched = [f["path"].name for j, f in enumerate(files) if j not in matched_files]
    missing = [t["title"] for i, t in enumerate(tracks) if i not in matches]
    if missing:
        print(f"\nIn the CSV but no file found ({len(missing)}):", *missing, sep="\n  ")
    if unmatched:
        print(f"\nFiles NOT renamed, no match in the CSV ({len(unmatched)}):", *unmatched, sep="\n  ")

    if ask(f"\nRename {len(pairs)} files? [y/N] ").lower() != "y":
        print("Nothing changed.")
        return

    log_file = folder / LOG_NAME
    log = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else {}
    originals = [log.get(old.name, old.name) for old, _ in pairs]  # keep the very first names

    rename_all(pairs)

    for old, _ in pairs:
        log.pop(old.name, None)
    log.update({new.name: original for (_, new), original in zip(pairs, originals)})
    log_file.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Done.")


# --- Library from Exportify ---
INDEX = ".library.json"  # track id -> file, inside the output folder


def save_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def newest_export():
    found = sorted(Path("~/Downloads").expanduser().glob("spotify_playlists*.zip"),
                   key=lambda p: p.stat().st_mtime)
    if not found:
        sys.exit("No export found. Click Export All on exportify.net, "
                 "or put the file after --update.")
    return [found[-1]]


def read_library(paths):
    """{track id: (track, [folder names])} from Exportify zips, CSVs or folders."""
    sheets = []  # (list name, CSV text)
    for path in (Path(p).expanduser() for p in paths):
        print(f"Reading {path}")
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as z:
                sheets += [(Path(n).stem, z.read(n).decode("utf-8-sig"))
                           for n in z.namelist() if n.lower().endswith(".csv")]
        else:
            files = sorted(path.glob("*.csv")) if path.is_dir() else [path]
            sheets += [(f.stem, f.read_text(encoding="utf-8-sig")) for f in files]
    wanted = {}
    for name, text in sheets:
        folder = safe_name(name.replace("_", " "))
        for row in csv.DictReader(io.StringIO(text, newline="")):
            uri = row.get("Track URI") or ""
            title = (row.get("Track Name") or "").strip()
            if not uri.startswith("spotify:track:") or not title:
                continue
            artists = row.get("Artist Name(s)") or row.get("Artist Name") or ""
            length = row.get("Duration (ms)") or row.get("Track Duration (ms)") or "0"
            track = {"name": title, "duration_ms": int(length),
                     "artists": [{"name": re.split(r"[;,]", artists)[0].strip()}]}
            folders = wanted.setdefault(uri.split(":")[-1], (track, []))[1]
            if folder not in folders:
                folders.append(folder)
    if not wanted:
        sys.exit("No songs found. Is this an Exportify export?")
    return wanted


def link_into(source, folder):
    """Put a song in one more folder. A hard link takes no extra space."""
    folder.mkdir(parents=True, exist_ok=True)
    if source.parent == folder:
        return
    info = source.stat()
    for f in folder.iterdir():
        other = f.stat()
        if other.st_ino == info.st_ino or (f.name == source.name and other.st_size == info.st_size):
            return
    target = free_path(folder, source.stem).with_suffix(source.suffix)
    try:
        os.link(source, target)
    except OSError:  # drive without hard links
        shutil.copy2(source, target)


def record_track(track_id, track, folder, parec, pool, player, delay):
    """Play one track and record it. Returns its SongFile, or None if not complete."""
    read_song, open_uri, pause, play, rewind = player

    def is_ad(song):
        return song is not None and ("/ad/" in song.track or ":ad:" in song.track)

    def audio(timeout):
        if not select.select([parec.stdout], [], [], timeout)[0]:
            return b""
        data = os.read(parec.stdout.fileno(), 65536)
        if not data:
            sys.exit("parec stopped. Check your audio server.")
        return data

    def wait_out_ads():
        """An ad ignores other commands, so let it finish."""
        while is_ad(song := read_song()):
            if not song.playing:
                play()
            while audio(0):
                pass
            time.sleep(0.2)

    def drop(seconds):
        """Wait and throw away the audio."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            audio(0.05)

    wait_out_ads()
    pause()
    time.sleep(0.5)
    while audio(0):  # throw away old audio
        pass
    open_uri(f"spotify:track:{track_id}")
    buffer, file = bytearray(), None
    deadline, stop_at, paused_since = time.monotonic() + 15, None, None
    seen, ads = time.monotonic(), 0
    rewound = False
    try:
        while True:
            buffer += audio(0.05)
            song = read_song()
            now = time.monotonic()
            if song is None:  # one slow D-Bus answer is fine
                if now - seen > 10:
                    sys.exit("Spotify closed.")
                continue
            seen = now
            ad = is_ad(song)
            same = not ad and (
                re.split(r"[/:]", song.track)[-1] == track_id
                or (norm(song.title) == norm(track["name"])
                    and norm(song.artist) == norm(track["artists"][0]["name"])))
            if file is None:
                if same and song.playing and not rewound:
                    # Spotify starts a song, then starts it again.
                    # Let that happen, pause, go back to 0:00 and record from there.
                    drop(1)
                    pause()
                    drop(0.5)
                    rewind(song.track)
                    drop(0.5)
                    paused = read_song()
                    buffer.clear()
                    if paused and not paused.playing and paused.pos < 0.5:
                        play()
                    else:
                        print("      rewind failed, the start may stutter")
                        open_uri(f"spotify:track:{track_id}")
                    rewound = True
                    seen = time.monotonic()
                    deadline = seen + 15
                    continue
                elif same and song.playing:
                    file = SongFile(folder, song, pool)
                    sound = len(buffer) - len(buffer.lstrip(b"\0"))  # leading silence
                    del buffer[:sound - sound % FRAME]
                elif ad and ads < 5:  # ad first, then ask for the song again
                    print("      waiting for an ad")
                    wait_out_ads()
                    buffer.clear()
                    open_uri(f"spotify:track:{track_id}")
                    ads += 1
                    seen = time.monotonic()
                    deadline = seen + 15
                    continue
                elif now > deadline:
                    break
                else:
                    continue
            ended = False
            if stop_at is None and not same:
                stop_at = now if ad else now + delay  # Spotify moved on
            if stop_at is None and not song.playing:
                paused_since = paused_since or now
                ended = file.full() or now - paused_since > 30
            else:
                paused_since = None
            cut = len(buffer) - len(buffer) % FRAME
            if paused_since is None or ended:
                file.wav.writeframes(bytes(buffer[:cut]))
            del buffer[:cut]
            if (ended or (stop_at is not None and now >= stop_at)
                    or file.seconds() >= file.song.length + 1):
                break
    except BaseException:  # Ctrl+C: drop the half song
        if file:
            file.discard()
        raise
    finally:
        if not is_ad(read_song()):
            pause()
    if file is None:
        return None
    if not file.full():
        file.discard()
        return None
    file.close()
    return file


def update_library(root, wanted, player, delay):
    """Record every listed song that is not on disk yet."""
    for name, count in Counter(f for _, folders in wanted.values() for f in folders).items():
        print(f"  {name}: {count}")
    index_file = root / INDEX
    index = json.loads(index_file.read_text(encoding="utf-8")) if index_file.exists() else {}
    todo = []
    for track_id, (track, folders) in wanted.items():
        path = root / index[track_id] if track_id in index else None
        if not (path and path.is_file()):
            probe = Song(track_id, "", 0, 0, False, title=track["name"],
                         artist=track["artists"][0]["name"])
            places = [root, *(root / f for f in folders)]
            path = next((found for p in places if p.is_dir()
                         and (found := have_full(p, probe))), None)
            if path:
                index[track_id] = str(path.relative_to(root))
        if path:
            for folder in folders:
                link_into(path, root / folder)
        else:
            todo.append((track_id, track, folders))
    save_json(index_file, index)
    hours = sum(t["duration_ms"] for _, t, _ in todo) / 3.6e6
    print(f"{len(wanted)} songs in your library. {len(todo)} to record, about {hours:.1f} hours.")
    if not todo:
        return

    def register(path, track_id, folders):  # runs after the FLAC is made
        final = path.with_suffix(".flac")
        if not final.exists():
            final = path  # ffmpeg failed, the WAV stays
        index[track_id] = str(final.relative_to(root))
        save_json(index_file, index)
        for folder in folders:
            link_into(final, root / folder)

    parec = start_parec()
    pool = ThreadPoolExecutor(max_workers=1)
    jobs, failed, misses = [], [], 0
    try:
        for number, (track_id, track, folders) in enumerate(todo, 1):
            print(f"[{number}/{len(todo)}] {track['name']}")
            target = root / folders[0]
            target.mkdir(parents=True, exist_ok=True)
            file = record_track(track_id, track, target, parec, pool, player, delay)
            misses = 0 if file else misses + 1
            if file:
                jobs.append(pool.submit(register, file.path, track_id, folders))
            else:
                failed.append(f"{track['artists'][0]['name']} - {track['name']}")
                if misses == 5:
                    print("5 songs in a row failed. Check Spotify, then run --update again.")
                    break
    except KeyboardInterrupt:
        print("\nStopped. Run --update again to continue.")
    finally:
        parec.terminate()
        parec.wait()
        pool.shutdown(wait=True)
    for job in jobs:
        if job.exception():
            print(f"Could not file a song: {job.exception()}")
    if failed:
        print(f"Not recorded ({len(failed)}), --update tries again:", *failed, sep="\n  ")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="~/Recordings", help="folder for the files")
    ap.add_argument("--delay", type=float, default=0, help="ms to cut later than Spotify reports")
    ap.add_argument("--player", default="spotify", help="MPRIS player name")
    ap.add_argument("--csv", nargs="+", help="Exportify CSV file(s): number songs in this order")
    ap.add_argument("--number-only", action="store_true", help="number now, do not record")
    ap.add_argument("--no-zeros", action="store_true", help="use 1, 2, 3 instead of 001, 002, 003")
    ap.add_argument("--undo", action="store_true", help="restore the original names")
    ap.add_argument("--update", nargs="*", metavar="EXPORT",
                    help="record new songs from Exportify files "
                         "(default: newest spotify_playlists*.zip in ~/Downloads)")
    args = ap.parse_args()
    if args.update is not None and (args.csv or args.undo):
        ap.error("--update does not work with --csv or --undo")
    if not shutil.which("ffmpeg"):
        ap.error("ffmpeg is missing. Run: sudo pacman -S ffmpeg")

    folder = Path(args.out).expanduser()
    if args.number_only and not args.csv:
        ap.error("--number-only needs --csv")
    if (args.undo or args.number_only) and not folder.is_dir():
        ap.error(f"Not a folder: {folder}")
    if args.undo:
        return undo(folder)
    if args.csv:
        load_tracks(args.csv)  # a bad CSV must fail now, not after recording
    if args.number_only:
        return number_songs(folder, args.csv, args.no_zeros)

    wanted = None
    if args.update is not None:  # a bad export must fail before we touch Spotify
        wanted = read_library(args.update or newest_export())

    from gi.repository import Gio, GLib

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

    def command(method, params=None):
        try:
            call(player, PATH, IFACE, method, params)
        except GLib.Error as e:
            print(f"Spotify did not answer {method}: {e.message}")

    if wanted:
        if read_song() is None:
            sys.exit("Open Spotify first.")
        controls = (read_song,
                    lambda uri: command("OpenUri", GLib.Variant("(s)", (uri,))),
                    lambda: command("Pause"),
                    lambda: command("Play"),
                    lambda track: command("SetPosition", GLib.Variant("(ox)", (track, 0))))
        return update_library(folder, wanted, controls, args.delay / 1000)

    # --- Main loop ---
    rec = Recorder(folder, args.delay / 1000, skip)
    next_poll = 0.0
    print("Waiting for Spotify to play. Ctrl+C to quit.")
    try:
        while True:
            if time.monotonic() >= next_poll:
                rec.update(read_song())
                next_poll = time.monotonic() + 0.02
            rec.cut_if_due()
            if select.select([rec.proc.stdout], [], [], 0.02)[0] and not rec.pump():
                print("parec stopped. Check your audio server.")
                break
    except KeyboardInterrupt:
        pass
    finally:
        rec.close()
    print(f"Full songs saved: {len(rec.done)}. Skipped: {len(rec.skipped)}. Folder: {folder}")
    if args.csv:
        number_songs(folder, args.csv, args.no_zeros)


if __name__ == "__main__":
    main()
