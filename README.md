# record.py

Records Sp0tify on Linux and saves one FLAC per song, with cover art.

- Starts recording when music plays
- Tags each file with title, artist and album
- Skips songs you already have
- Records your whole library into folders with `--update`
- Works with a free account
- Leaves out ads and pauses
- Numbers files in playlist order with `--csv`

Not affiliated with Sp0tify.

## Requirements

- Linux with PulseAudio, or PipeWire with pipewire-pulse
- The Sp0tify desktop app
- Python 3.8 or newer, with PyGObject
- parec and ffmpeg

## Install

Download or clone this repo, then run this in its folder:

```sh
sh install.sh
```

The installer covers the Debian/Ubuntu, Fedora, Arch and openSUSE families. On other distros, install the requirements yourself.

## Record what you play

1. Open Sp0tify.
2. Start the recorder:
   ```sh
   python3 record.py
   ```
3. Play a playlist or album from the start of the first song.

Recording happens in real time, and files land in `~/Recordings`. The recorder skips to the next song when you already have the current one.

Press Ctrl+C to stop. The recorder finishes saving first. With Repeat off, press Ctrl+C after the last song ends. With Repeat on, press Ctrl+C once you see only `SKIP` lines.

## Record your library

1. Open [exportify.net](https://exportify.net), log in and click "Export All". Save the zip to `~/Downloads`.
2. Open the Sp0tify desktop app.
3. Run:
   ```sh
   python3 record.py --update
   ```

- Each list gets its own folder, such as `~/Recordings/liked songs`.
- A song in several lists records once. The other folders get a hard link, which takes no extra space. Drives without hard links get a copy.
- For new songs, export again and run the same command. It records only missing songs.
- It deletes half songs and retries them on the next run.
- It stops after 5 failed songs in a row.
- 1,000 songs at 3.5 minutes take about 58 hours, plus ads.

`--update` picks the newest `spotify_playlists*.zip` in `~/Downloads`. You can also name a zip, CSV files or a folder of CSV files:

```sh
python3 record.py --update ~/Downloads/gym_mix.csv
```

## Number songs in playlist order

```sh
# record, then number after Ctrl+C
python3 record.py --csv playlist.csv

# number existing files
python3 record.py --csv playlist.csv --number-only

# restore the original names
python3 record.py --undo
```

To number a folder made by `--update`, unzip the export and run:

```sh
python3 record.py --out "~/Recordings/gym mix" --csv gym_mix.csv --number-only
```

The script asks before it renames anything.

## Options

| Option | Default | What it does |
|---|---|---|
| `--out FOLDER` | `~/Recordings` | Sets where files go |
| `--delay MS` | `0` | Cuts between songs this many milliseconds later |
| `--player NAME` | `spotify` | Sets the MPRIS player to watch |
| `--update [EXPORT ...]` | newest export | Records missing songs from your library |
| `--csv FILE ...` | none | Numbers songs in CSV order |
| `--number-only` | off | Numbers without recording (needs `--csv`) |
| `--no-zeros` | off | Uses 1, 2, 3 instead of 001, 002, 003 |
| `--undo` | off | Restores the original names |

```sh
python3 record.py --out ~/Music/recorded --delay 200
```

## Files

- `Title.flac` is a full recording. The artist is in the tags.
- Older `Artist - Title.flac` files still count.
- `Title (partial).flac` got cut short. The recorder records that song again next time.
- Without `--update`, the recorder checks only the output folder, not its subfolders.
- The recorder never overwrites files. New copies get (2), (3) and so on.
- It throws away clips under 2 seconds.
- If the cover download fails, it saves the song without a cover.
- If ffmpeg fails, it keeps the WAV file.
- `.library.json` tracks what `--update` recorded.
- `rename_log.json` stores the original names for `--undo`.

## Tips for clean recordings

- The recorder captures your default audio output. Mute notifications and close other audio.
- Set Sp0tify's volume to maximum.
- Turn off Autoplay, Crossfade and Automix in Sp0tify.
- If the end of one song shows up at the start of the next file, raise `--delay`.
- A free account streams at up to 160 kbps. FLAC does not add quality.

## Legal

Sp0tify's User Guidelines prohibit recording its content unless its agreements or applicable law allow it. `--update` also plays songs by script, which can get your account blocked. Check what applies to you, and don't share recordings.
