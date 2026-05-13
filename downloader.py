import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
import yt_dlp


SITE_PATTERNS = {
    "YouTube": [r"(youtube\.com|youtu\.be)"],
    "Bilibili": [r"(bilibili\.com|b23\.tv)"],
    "Twitter": [r"(twitter\.com|x\.com)"],
    "TikTok": [r"(tiktok\.com|douyin\.com)"],
    "Instagram": [r"instagram\.com"],
    "Vimeo": [r"vimeo\.com"],
    "Facebook": [r"facebook\.com|fb\.watch"],
}

AUDIO_FORMATS = {"wav", "flac", "mp3"}
AUDIO_QUALITY = {
    "mp3": {"preferredquality": "320"},
    "wav": {},
    "flac": {},
}

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)
BILIBILI_API_REFERER = "https://www.bilibili.com/"
BILIBILI_AUTO_COOKIE_BROWSERS = ("edge", "chrome", "firefox")
BILIBILI_ALLOWED_QUERY_PARAMS = {"p", "t", "start_progress", "start_time"}
BILIBILI_PREFERRED_QUALITY = 80

MessageCallback = Callable[[str], None]
ProgressCallback = Callable[[dict], None]


def detect_site(url: str) -> str:
    for site, patterns in SITE_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, url, re.IGNORECASE):
                return site
    return "Unknown"


def normalize_url(url: str, site: str | None = None) -> str:
    normalized = url.strip()
    if not normalized:
        return normalized

    resolved_site = site or detect_site(normalized)
    if resolved_site != "Bilibili":
        return normalized

    parts = urlsplit(normalized)
    if not parts.scheme or not parts.netloc:
        return normalized

    filtered_query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key in BILIBILI_ALLOWED_QUERY_PARAMS
    ]
    normalized_path = parts.path.rstrip("/") or "/"
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        normalized_path,
        urlencode(filtered_query, doseq=True),
        "",
    ))


def is_ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def create_http_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    return session


def build_http_headers(site: str, user_agent: str | None = None) -> dict:
    headers = {"User-Agent": user_agent or DEFAULT_USER_AGENT}
    if site == "Bilibili":
        headers.update({
            "Referer": BILIBILI_API_REFERER,
            "Origin": "https://www.bilibili.com",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })
    return headers


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\/\\:*?"<>|]', "", name).strip()
    return cleaned or "bilibili_video"


def parse_bilibili_video_ref(url: str) -> tuple[str, str]:
    bvid_match = re.search(r"/video/(BV[0-9A-Za-z]+)", url, re.IGNORECASE)
    if bvid_match:
        return "bvid", bvid_match.group(1)

    aid_match = re.search(r"/video/av(\d+)", url, re.IGNORECASE)
    if aid_match:
        return "aid", aid_match.group(1)

    raise ValueError("暂不支持当前 Bilibili 链接格式，请使用标准视频页链接。")


def get_bilibili_page_number(url: str) -> int:
    page_match = re.search(r"[?&]p=(\d+)", url)
    return max(1, int(page_match.group(1))) if page_match else 1


def fetch_json(session: requests.Session, url: str, headers: dict) -> dict:
    response = session.get(url, headers=headers, timeout=20)
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") not in (0, None):
        raise RuntimeError(f"Bilibili 接口返回错误: {payload.get('message') or payload.get('code')}")
    return payload


def get_bilibili_view_data(session: requests.Session, url: str, headers: dict) -> dict:
    ref_kind, ref_value = parse_bilibili_video_ref(url)
    api_url = f"https://api.bilibili.com/x/web-interface/view?{ref_kind}={ref_value}"
    payload = fetch_json(session, api_url, headers)
    data = payload.get("data") or {}
    if not data:
        raise RuntimeError("Bilibili 视频信息为空。")
    return data


def select_bilibili_page(view_data: dict, page_number: int) -> dict:
    pages = view_data.get("pages") or []
    if not pages:
        cid = view_data.get("cid")
        if cid is None:
            raise RuntimeError("未找到视频分P信息。")
        return {
            "cid": cid,
            "page": 1,
            "part": view_data.get("title") or "P1",
        }

    if page_number > len(pages):
        raise RuntimeError(f"该视频只有 {len(pages)} 个分P，无法下载第 {page_number} 集。")
    return pages[page_number - 1]


def get_bilibili_playurl_data(
    session: requests.Session,
    aid: int | str,
    cid: int | str,
    headers: dict,
    quality: int = BILIBILI_PREFERRED_QUALITY,
) -> dict:
    api_url = f"https://api.bilibili.com/x/player/playurl?avid={aid}&cid={cid}&qn={quality}"
    payload = fetch_json(session, api_url, headers)
    data = payload.get("data") or {}
    if not data.get("durl"):
        raise RuntimeError("未从 Bilibili 播放接口拿到可下载的视频流。")
    return data


def send_progress(
    progress_callback: ProgressCallback | None,
    *,
    downloaded: int,
    total: int | None,
    speed: float,
) -> None:
    if progress_callback is None:
        return
    event = {
        "status": "downloading",
        "downloaded_bytes": downloaded,
        "total_bytes": total,
        "speed": speed,
    }
    if total:
        event["percent"] = downloaded / total * 100
    progress_callback(event)


def download_http_file(
    session: requests.Session,
    url: str,
    destination: Path,
    headers: dict,
    progress_callback: ProgressCallback | None,
) -> None:
    with session.get(url, headers=headers, stream=True, timeout=30) as response:
        response.raise_for_status()

        total = int(response.headers.get("Content-Length", "0")) or None
        downloaded = 0
        started = time.time()

        with destination.open("wb") as file_obj:
            for chunk in response.iter_content(chunk_size=1024 * 512):
                if not chunk:
                    continue
                file_obj.write(chunk)
                downloaded += len(chunk)
                elapsed = max(time.time() - started, 0.001)
                send_progress(progress_callback, downloaded=downloaded, total=total, speed=downloaded / elapsed)


def concat_bilibili_segments(segment_paths: list[Path], output_path: Path) -> None:
    if len(segment_paths) == 1:
        shutil.copyfile(segment_paths[0], output_path)
        return

    concat_list = output_path.with_suffix(".concat.txt")
    concat_text = "".join(f"file '{segment.as_posix()}'\n" for segment in segment_paths)
    concat_list.write_text(concat_text, encoding="utf-8")
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c",
                "copy",
                str(output_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    finally:
        if concat_list.exists():
            concat_list.unlink()


def convert_audio(input_path: Path, output_path: Path, audio_fmt: str) -> None:
    command = ["ffmpeg", "-y", "-i", str(input_path), "-vn"]
    if audio_fmt == "mp3":
        command.extend(["-codec:a", "libmp3lame", "-b:a", "320k"])
    elif audio_fmt == "wav":
        command.extend(["-codec:a", "pcm_s16le"])
    elif audio_fmt == "flac":
        command.extend(["-codec:a", "flac"])
    else:
        raise ValueError(f"不支持的音频格式: {audio_fmt}")

    command.append(str(output_path))
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def make_unique_path(path: Path) -> Path:
    """Return a non-existing sibling path without deleting user files."""
    if not path.exists():
        return path

    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate

    raise RuntimeError(f"无法生成唯一输出文件名: {path}")


def build_bilibili_output_name(view_data: dict, page_data: dict) -> str:
    video_title = sanitize_filename(view_data.get("title") or "bilibili_video")
    page_part = sanitize_filename(page_data.get("part") or "")
    page_number = page_data.get("page") or 1
    if page_number > 1 and page_part and page_part != video_title:
        return f"{video_title} - P{page_number} - {page_part}"
    if page_number > 1:
        return f"{video_title} - P{page_number}"
    return video_title


def download_bilibili_direct(
    url: str,
    output_dir: Path,
    audio_fmt: str | None,
    *,
    message_callback: MessageCallback | None,
    progress_callback: ProgressCallback | None,
    user_agent: str | None,
) -> Path:
    headers = build_http_headers("Bilibili", user_agent)
    with create_http_session() as session:
        view_data = get_bilibili_view_data(session, url, headers)
        page_number = get_bilibili_page_number(url)
        page_data = select_bilibili_page(view_data, page_number)
        aid = view_data["aid"]
        cid = page_data["cid"]
        play_data = get_bilibili_playurl_data(session, aid, cid, headers)

        quality = play_data.get("quality")
        quality_label = next(
            (
                desc
                for desc, qn in zip(
                    play_data.get("accept_description") or [],
                    play_data.get("accept_quality") or [],
                )
                if qn == quality
            ),
            str(quality),
        )

        output_name = build_bilibili_output_name(view_data, page_data)
        emit_message(message_callback, "Bilibili 下载方式: 直连官方播放接口（不使用浏览器 Cookies）")
        emit_message(message_callback, f"视频标题  : {output_name}")
        emit_message(message_callback, f"分P信息    : P{page_data.get('page', 1)} / cid={cid}")
        emit_message(message_callback, f"实际清晰度: {quality_label}")

        temp_dir = output_dir / f".mvtmp_{int(time.time() * 1000)}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        try:
            segment_paths: list[Path] = []
            durl_list = play_data.get("durl") or []
            for index, item in enumerate(durl_list, start=1):
                segment_path = temp_dir / f"segment_{index:03d}.mp4"
                emit_message(message_callback, f"开始下载片段 {index}/{len(durl_list)}...")
                download_http_file(session, item["url"], segment_path, headers, progress_callback)
                segment_paths.append(segment_path)

            merged_video_path = temp_dir / f"{output_name}.mp4"
            if progress_callback is not None:
                progress_callback({"status": "processing"})
            concat_bilibili_segments(segment_paths, merged_video_path)

            if audio_fmt:
                if not is_ffmpeg_available():
                    raise RuntimeError("当前未检测到 ffmpeg，无法提取音频。")
                final_path = make_unique_path(output_dir / f"{output_name}.{audio_fmt}")
                emit_message(message_callback, f"正在转换为 {audio_fmt.upper()}...")
                convert_audio(merged_video_path, final_path, audio_fmt)
                return final_path

            final_path = make_unique_path(output_dir / f"{output_name}.mp4")
            shutil.copyfile(merged_video_path, final_path)
            return final_path
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


def is_bilibili_anti_bot_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return (
        "http error 412" in message
        or "precondition failed" in message
        or "request is blocked by server (412)" in message
    )


def is_cookie_source_error(exc: Exception) -> bool:
    message = str(exc).lower()
    cookie_keywords = ("cookie", "cookies", "browser", "profile", "keyring")
    failure_keywords = ("not found", "failed", "unable", "unsupported", "decrypt")
    return any(word in message for word in cookie_keywords) and any(word in message for word in failure_keywords)


def build_cookie_browser_sequence(site: str, browser_cookies: str | None) -> list[str | None]:
    if not browser_cookies:
        return [None]
    if browser_cookies == "auto":
        if site == "Bilibili":
            return [None, *BILIBILI_AUTO_COOKIE_BROWSERS]
        return [None]
    return [browser_cookies]


def format_download_error(site: str, browser_cookies: str | None, exc: Exception) -> str:
    original = str(exc)
    if site != "Bilibili" or not is_bilibili_anti_bot_error(exc):
        return original

    if browser_cookies:
        return (
            "Bilibili 返回 HTTP 412，说明当前请求仍被站点拦截。"
            "请先在同一网络、同一浏览器里打开该视频确认能正常播放，再重试；"
            "如果刚刚连续尝试过多次，也可能是临时限流，等几分钟后再试。\n"
            f"原始错误: {original}"
        )

    return (
        "Bilibili 返回 HTTP 412，当前匿名请求被站点拦截。"
        "请在界面里把“浏览器 Cookies”改成“自动尝试（推荐）”"
        "或你当前登录 B 站的浏览器，然后重试。\n"
        f"原始错误: {original}"
    )


def emit_message(callback: MessageCallback | None, message: str) -> None:
    if callback is None:
        return
    callback(message)


def console_log(message: str) -> None:
    print(message)


def console_progress(event: dict) -> None:
    status = event.get("status")
    if status == "downloading":
        total = event.get("total_bytes")
        downloaded = event.get("downloaded_bytes", 0)
        speed = event.get("speed") or 0
        percent = event.get("percent")
        if total and percent is not None:
            speed_mb = speed / 1024 / 1024
            bar_len = 30
            filled = int(bar_len * downloaded / total)
            bar = "#" * filled + "-" * (bar_len - filled)
            print(f"\r  [{bar}] {percent:5.1f}%  {speed_mb:.1f} MB/s", end="", flush=True)
    elif status == "processing":
        print(f"\r  下载完成，正在转换...{' ' * 30}")
    elif status == "completed":
        print()


def make_progress_hook(progress_callback: ProgressCallback | None) -> Callable[[dict], None]:
    def hook(data: dict) -> None:
        if progress_callback is None:
            return

        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            downloaded = data.get("downloaded_bytes", 0)
            speed = data.get("speed") or 0
            event = {
                "status": "downloading",
                "downloaded_bytes": downloaded,
                "total_bytes": total,
                "speed": speed,
            }
            if total:
                event["percent"] = downloaded / total * 100
            progress_callback(event)
        elif status == "finished":
            progress_callback({"status": "processing"})

    return hook


def build_video_opts(
    output_dir: Path,
    site: str,
    progress_hook: Callable[[dict], None] | None,
    headers: dict,
    cookie_browser: str | None,
    cookie_file: Path | None,
) -> dict:
    opts = {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "outtmpl": str(output_dir / "%(title)s.%(ext)s"),
        "noplaylist": True,
        "postprocessors": [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}],
        "http_headers": headers,
        "overwrites": False,
    }
    if progress_hook is not None:
        opts["progress_hooks"] = [progress_hook]
    if site == "Bilibili":
        opts["format"] = "bestvideo+bestaudio/best"
    if cookie_browser is not None:
        opts["cookiesfrombrowser"] = (cookie_browser, None, None, None)
    if cookie_file is not None:
        opts["cookiefile"] = str(cookie_file)
    return opts


def build_audio_opts(
    output_dir: Path,
    audio_fmt: str,
    progress_hook: Callable[[dict], None] | None,
    headers: dict,
    cookie_browser: str | None,
    cookie_file: Path | None,
    site: str,
) -> dict:
    postprocessor = {
        "key": "FFmpegExtractAudio",
        "preferredcodec": audio_fmt,
    }
    postprocessor.update(AUDIO_QUALITY.get(audio_fmt, {}))

    opts = {
        "format": "bestaudio/best",
        "outtmpl": str(output_dir / "%(title)s.%(ext)s"),
        "noplaylist": True,
        "postprocessors": [postprocessor],
        "http_headers": headers,
        "overwrites": False,
    }
    if progress_hook is not None:
        opts["progress_hooks"] = [progress_hook]
    if cookie_browser is not None:
        opts["cookiesfrombrowser"] = (cookie_browser, None, None, None)
    if cookie_file is not None:
        opts["cookiefile"] = str(cookie_file)
    return opts


def find_newest(output_dir: Path, ext: str) -> Path | None:
    files = sorted(output_dir.glob(f"*.{ext}"), key=os.path.getmtime, reverse=True)
    return files[0] if files else None


def snapshot_output_files(output_dir: Path) -> dict[Path, float]:
    if not output_dir.exists():
        return {}
    return {
        path: path.stat().st_mtime
        for path in output_dir.iterdir()
        if path.is_file()
    }


def find_changed_output(
    output_dir: Path,
    before: dict[Path, float],
    expected_ext: str,
) -> Path | None:
    candidates: list[Path] = []
    for path in output_dir.iterdir():
        if not path.is_file() or path.suffix.lower() != f".{expected_ext.lower()}":
            continue
        previous_mtime = before.get(path)
        if previous_mtime is None or path.stat().st_mtime > previous_mtime:
            candidates.append(path)

    if candidates:
        return max(candidates, key=lambda item: item.stat().st_mtime)
    return find_newest(output_dir, expected_ext)


def download(
    url: str,
    output_dir: Path,
    audio_fmt: str | None,
    *,
    message_callback: MessageCallback | None = console_log,
    progress_callback: ProgressCallback | None = console_progress,
    browser_cookies: str | None = None,
    cookie_file: str | Path | None = None,
    user_agent: str | None = None,
) -> Path | None:
    normalized_audio_fmt = audio_fmt.lower() if audio_fmt else None
    if normalized_audio_fmt and normalized_audio_fmt not in AUDIO_FORMATS:
        raise ValueError(f"不支持的音频格式: {audio_fmt}")

    site = detect_site(url)
    normalized_url = normalize_url(url, site)
    mode = f"音频 ({normalized_audio_fmt.upper()})" if normalized_audio_fmt else "视频 (MP4)"
    emit_message(message_callback, f"检测到来源: {site}")
    emit_message(message_callback, f"输出格式  : {mode}")
    emit_message(message_callback, f"输出目录  : {output_dir}")
    if normalized_url != url.strip():
        emit_message(message_callback, f"规范化链接: {normalized_url}")

    if not is_ffmpeg_available():
        emit_message(message_callback, "警告: 未在 PATH 中检测到 ffmpeg，合并或转换步骤可能失败。")

    output_dir.mkdir(parents=True, exist_ok=True)

    if site == "Bilibili" and cookie_file is None and browser_cookies in (None, "auto"):
        try:
            result = download_bilibili_direct(
                normalized_url,
                output_dir,
                normalized_audio_fmt,
                message_callback=message_callback,
                progress_callback=progress_callback,
                user_agent=user_agent,
            )
        except Exception as exc:
            emit_message(message_callback, f"Bilibili 直连下载失败，改用 yt-dlp 重试: {exc}")
            if browser_cookies is None:
                browser_cookies = "auto"
        else:
            emit_message(message_callback, f"完成！文件保存至: {result}")
            if progress_callback is not None:
                progress_callback(
                    {
                        "status": "completed",
                        "path": str(result),
                    }
                )
            return result

    if browser_cookies == "auto":
        emit_message(message_callback, "浏览器 Cookies: 自动尝试")
    elif browser_cookies:
        emit_message(message_callback, f"浏览器 Cookies: {browser_cookies.capitalize()}")
    if cookie_file:
        emit_message(message_callback, f"Cookie 文件 : {cookie_file}")

    progress_hook = make_progress_hook(progress_callback)
    cookie_path = Path(cookie_file).expanduser() if cookie_file else None
    headers = build_http_headers(site, user_agent)
    browser_sequence = build_cookie_browser_sequence(site, browser_cookies)
    retry_started = False
    last_exception: Exception | None = None
    ext = normalized_audio_fmt if normalized_audio_fmt else "mp4"
    result: Path | None = None

    for attempt_index, cookie_browser in enumerate(browser_sequence):
        opts = (
            build_audio_opts(output_dir, normalized_audio_fmt, progress_hook, headers, cookie_browser, cookie_path, site)
            if normalized_audio_fmt
            else build_video_opts(output_dir, site, progress_hook, headers, cookie_browser, cookie_path)
        )
        before_files = snapshot_output_files(output_dir)

        if cookie_browser is not None:
            emit_message(message_callback, f"正在尝试读取 {cookie_browser.capitalize()} 的浏览器 Cookies...")

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(normalized_url, download=False)
                emit_message(message_callback, f"视频标题  : {info.get('title', 'unknown')}")
                emit_message(message_callback, "开始下载...")
                ydl.download([normalized_url])
            result = find_changed_output(output_dir, before_files, ext)
            last_exception = None
            break
        except Exception as exc:
            last_exception = exc
            auto_retry_enabled = browser_cookies == "auto" and site == "Bilibili"
            can_try_next_browser = attempt_index < len(browser_sequence) - 1

            if auto_retry_enabled and can_try_next_browser:
                if cookie_browser is None and is_bilibili_anti_bot_error(exc):
                    retry_started = True
                    emit_message(message_callback, "Bilibili 返回 412，开始自动尝试浏览器 Cookies...")
                    continue
                if retry_started and (is_bilibili_anti_bot_error(exc) or is_cookie_source_error(exc)):
                    emit_message(message_callback, f"{browser_sequence[attempt_index + 1].capitalize()} 将作为下一次 Cookies 尝试。")
                    continue

            if progress_callback is not None:
                progress_callback({"status": "error", "message": str(exc)})
            raise RuntimeError(format_download_error(site, browser_cookies, exc)) from exc

    if last_exception is not None:
        if progress_callback is not None:
            progress_callback({"status": "error", "message": str(last_exception)})
        raise RuntimeError(format_download_error(site, browser_cookies, last_exception)) from last_exception

    if result:
        emit_message(message_callback, f"完成！文件保存至: {result}")
    else:
        emit_message(message_callback, "完成！请查看输出目录。")

    if progress_callback is not None:
        progress_callback(
            {
                "status": "completed",
                "path": str(result) if result else "",
            }
        )

    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="下载视频并转换为 MP4 / WAV / FLAC / MP3",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python downloader.py https://www.youtube.com/watch?v=xxx
  python downloader.py https://www.bilibili.com/video/BVxxx --audio mp3
  python downloader.py https://youtu.be/xxx --audio flac -o ./music
  python downloader.py https://youtu.be/xxx --audio wav
  python downloader.py https://www.bilibili.com/video/BVxxx --cookies-from-browser auto
        """,
    )
    parser.add_argument("url", help="视频链接")
    parser.add_argument(
        "--audio",
        "-a",
        metavar="FORMAT",
        choices=sorted(AUDIO_FORMATS),
        help="只提取音频并转换格式: wav / flac / mp3",
    )
    parser.add_argument(
        "--output",
        "-o",
        metavar="DIR",
        default=None,
        help="输出目录（默认: ./downloads）",
    )
    parser.add_argument(
        "--cookies-from-browser",
        choices=["auto", "edge", "chrome", "firefox", "safari", "opera", "brave", "vivaldi"],
        default=None,
        help="从浏览器读取 Cookies；Bilibili 失败重试时推荐 auto。",
    )
    parser.add_argument(
        "--cookie-file",
        metavar="FILE",
        default=None,
        help="Netscape 格式 Cookies 文件路径。",
    )
    parser.add_argument(
        "--user-agent",
        metavar="UA",
        default=None,
        help="自定义请求 User-Agent。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    output_dir = Path(args.output).expanduser() if args.output else Path.cwd() / "downloads"
    try:
        download(
            args.url,
            output_dir,
            args.audio,
            browser_cookies=args.cookies_from_browser,
            cookie_file=args.cookie_file,
            user_agent=args.user_agent,
        )
    except Exception as exc:
        print(f"\n错误: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
