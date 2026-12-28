#!/bin/sh
# Install what record.py needs: Python 3, PyGObject, parec and ffmpeg.
set -e

SUDO=sudo
[ "$(id -u)" -eq 0 ] && SUDO=

has() { command -v "$1" >/dev/null 2>&1; }

if has apt-get; then       # Debian, Ubuntu, Mint, Pop!_OS
    $SUDO apt-get update
    $SUDO apt-get install python3 python3-gi pulseaudio-utils ffmpeg
elif has dnf; then         # Fedora
    ffmpeg=ffmpeg-free
    has ffmpeg && ffmpeg=  # keep an ffmpeg you already have (RPM Fusion)
    $SUDO dnf install python3 python3-gobject pulseaudio-utils $ffmpeg
elif has pacman; then      # Arch, EndeavourOS, Manjaro
    $SUDO pacman -S --needed python python-gobject libpulse ffmpeg
elif has zypper; then      # openSUSE
    $SUDO zypper install python3 python3-gobject pulseaudio-utils ffmpeg
else
    echo "Unknown distro. Install these yourself:"
    echo "Python 3.8+, PyGObject, parec (PulseAudio tools), ffmpeg"
    exit 1
fi

echo "Done. Start it with: python3 record.py"
