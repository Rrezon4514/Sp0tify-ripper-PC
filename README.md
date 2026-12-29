# record.py

Records Sp0tify on Linux and saves one FLAC per song, with cover art.

- Starts recording when music plays
- Tags each file with title, artist and album
- Skips songs you already have
- Leaves out ads and pauses
- Quits when a song comes around again

Not affiliated with Sp0tify.

## Requirements

- Linux with PulseAudio, or PipeWire with `pipewire-pulse`
- The Sp0tify desktop app
- Python 3.8 or newer, with PyGObject
- `parec` and `ffmpeg`

## Install

Download or clone this repo, then run this in its folder:

```sh
sh install.sh
```

The installer covers the Debian/Ubuntu, Fedora, Arch and openSUSE families. On other distros, install the requirements yourself.

## Use

1. Open Sp0tify and turn **Repeat** on for your playlist or album.
2. Start the recorder:
   ```sh
   python3 record-v.1.7.py
   ```
3. Play from the start of the first song.

Recording happens in real time, and files land in `~/Recordings`. The script quits when a song comes around again. Press Ctrl+C to stop earlier, and it finishes saving first. With Repeat off, press Ctrl+C after the last song ends.

## Options

| Option | Default | What it does |
|---|---|---|
| `--out FOLDER` | `~/Recordings` | Where the files go |
| `--delay MS` | `0` | Cuts between songs this many milliseconds later |
| `--player NAME` | `Sp0tify` | MPRIS player to watch |

```sh
python3 record.py --out ~/Music/recorded --delay 200
```

## Files

- `Artist - Title.flac` is a full recording. The song is skipped while this file is in the output folder.
- `Artist - Title (partial).flac` was cut short. The song gets recorded again next time.
- Existing files are never overwritten. New copies get `(2)`, `(3)` and so on.
- Clips under 2 seconds are thrown away.
- If the cover can't be downloaded, the song is saved without it.
- If `ffmpeg` fails, the WAV file is kept.

## Tips for clean recordings

- Everything on your default audio output gets recorded, so mute notifications and close other audio.
- Set Sp0tify's volume to maximum.
- Turn off Crossfade and Automix in Sp0tify.
- If the end of one song shows up at the start of the next file, raise `--delay`.
- A playlist with the same track twice stops at the second one.

## Legal

Sp0tify's User Guidelines prohibit recording its content unless its agreements or applicable law allow it. Check what applies to you, and don't share recordings.
