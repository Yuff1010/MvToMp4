# MvToMp4

MvToMp4 is a small Windows-friendly downloader for saving online videos as MP4, or extracting audio as MP3, WAV, or FLAC. It includes a Tkinter GUI and a command-line entry point.

## Features

- Download videos through `yt-dlp`.
- Direct Bilibili download path with yt-dlp fallback.
- Convert audio with `ffmpeg`.
- Edit MP3, WAV, and FLAC metadata and embedded cover art with `mutagen`.

## Setup

Install Python dependencies:

```powershell
python -m pip install -r requirements.txt
```

For local development and packaging:

```powershell
python -m pip install -r requirements-dev.txt
```

Install `ffmpeg` and make sure it is available on `PATH`; video merging and audio conversion depend on it.

## Usage

Run the GUI:

```powershell
python gui.py
```

Run from the command line:

```powershell
python downloader.py "https://www.youtube.com/watch?v=xxx"
python downloader.py "https://www.bilibili.com/video/BVxxx" --audio mp3
python downloader.py "https://www.bilibili.com/video/BVxxx" --cookies-from-browser auto
```

## Build

```powershell
.\build_exe.ps1
```

The packaged executable is written to `release\MvToMp4.exe`.

## Tests

```powershell
python -m unittest discover -s tests
```
