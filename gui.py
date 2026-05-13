import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from audio_tags import AudioMetadata, export_embedded_cover, get_audio_file_info, load_audio_metadata, save_audio_metadata
from downloader import download, is_ffmpeg_available


FORMAT_OPTIONS = {
    "视频 (MP4)": None,
    "音频 (MP3)": "mp3",
    "音频 (WAV)": "wav",
    "音频 (FLAC)": "flac",
}

AUDIO_FILE_TYPES = [
    ("音频文件", "*.mp3 *.wav *.flac"),
    ("MP3", "*.mp3"),
    ("WAV", "*.wav"),
    ("FLAC", "*.flac"),
    ("所有文件", "*.*"),
]

IMAGE_FILE_TYPES = [
    ("封面图片", "*.jpg *.jpeg *.png"),
    ("JPEG", "*.jpg *.jpeg"),
    ("PNG", "*.png"),
    ("所有文件", "*.*"),
]

EDITOR_FIELDS = [
    ("title", "歌曲名"),
    ("artist", "歌手"),
    ("album", "专辑"),
    ("album_artist", "专辑歌手"),
    ("track_number", "曲目号"),
    ("year", "年份"),
    ("genre", "流派"),
    ("comment", "备注"),
]

AUDIO_SUFFIXES = {".mp3", ".wav", ".flac"}


class DownloaderApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("MvToMp4")
        self.geometry("960x760")
        self.minsize(860, 640)

        self.url_var = tk.StringVar()
        self.output_var = tk.StringVar(value=str(Path.cwd() / "downloads"))
        self.format_var = tk.StringVar(value="视频 (MP4)")
        self.status_var = tk.StringVar(value="准备就绪")

        self.tag_file_var = tk.StringVar()
        self.tag_status_var = tk.StringVar(value="选择一个音频文件后，可以读取并修改歌曲信息。")
        self.file_info_var = tk.StringVar(value="文件信息: 未选择文件")
        self.cover_file_var = tk.StringVar()
        self.cover_status_var = tk.StringVar(value="封面状态: 保持文件当前封面不变")
        self.tag_vars = {key: tk.StringVar() for key, _ in EDITOR_FIELDS}
        self.remove_cover_on_save = False
        self.loaded_file_info = None

        self.event_queue: queue.Queue[dict] = queue.Queue()
        self.worker_thread: threading.Thread | None = None
        self.is_downloading = False

        self._build_ui()
        self.after(100, self._process_events)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        if not is_ffmpeg_available():
            self._append_log("警告: 未在 PATH 中检测到 ffmpeg，视频合并或音频转换可能失败。")

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.notebook = ttk.Notebook(self)
        self.notebook.grid(row=0, column=0, sticky="nsew")

        self.download_tab = ttk.Frame(self.notebook)
        self.editor_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.download_tab, text="下载")
        self.notebook.add(self.editor_tab, text="歌曲信息编辑")

        self._build_download_tab()
        self._build_editor_tab()

    def _build_download_tab(self) -> None:
        self.download_tab.columnconfigure(0, weight=1)
        self.download_tab.rowconfigure(1, weight=1)

        form = ttk.Frame(self.download_tab, padding=16)
        form.grid(row=0, column=0, sticky="ew")
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="视频链接").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=(0, 10))
        ttk.Entry(form, textvariable=self.url_var).grid(row=0, column=1, columnspan=2, sticky="ew", pady=(0, 10))

        ttk.Label(form, text="输出格式").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=(0, 10))
        self.format_box = ttk.Combobox(
            form,
            textvariable=self.format_var,
            values=list(FORMAT_OPTIONS.keys()),
            state="readonly",
        )
        self.format_box.grid(row=1, column=1, sticky="w", pady=(0, 10))

        ttk.Label(
            form,
            text="B 站会优先走直连接口下载；音频下载完成后，可切到“歌曲信息编辑”页写入标签和封面。",
        ).grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 10))

        ttk.Label(form, text="输出目录").grid(row=3, column=0, sticky="w", padx=(0, 12), pady=(0, 10))
        ttk.Entry(form, textvariable=self.output_var).grid(row=3, column=1, sticky="ew", pady=(0, 10))
        ttk.Button(form, text="选择目录", command=self._choose_output_dir).grid(
            row=3,
            column=2,
            sticky="e",
            padx=(12, 0),
            pady=(0, 10),
        )

        controls = ttk.Frame(form)
        controls.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        controls.columnconfigure(0, weight=1)

        self.start_button = ttk.Button(controls, text="开始下载", command=self._start_download)
        self.start_button.grid(row=0, column=1, sticky="e")
        ttk.Button(controls, text="打开输出目录", command=self._open_output_dir).grid(
            row=0,
            column=2,
            sticky="e",
            padx=(10, 0),
        )

        content = ttk.Frame(self.download_tab, padding=(16, 0, 16, 16))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(2, weight=1)

        ttk.Label(content, textvariable=self.status_var).grid(row=0, column=0, sticky="w")

        self.progress = ttk.Progressbar(content, mode="determinate", maximum=100)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(8, 12))

        log_frame = ttk.LabelFrame(content, text="运行日志", padding=8)
        log_frame.grid(row=2, column=0, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        self.log_text = tk.Text(log_frame, wrap="word", height=18, state="disabled")
        self.log_text.grid(row=0, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    def _build_editor_tab(self) -> None:
        self.editor_tab.columnconfigure(0, weight=1)
        self.editor_tab.rowconfigure(0, weight=1)

        container = ttk.Frame(self.editor_tab, padding=16)
        container.grid(row=0, column=0, sticky="nsew")
        container.columnconfigure(1, weight=1)
        container.rowconfigure(10 + len(EDITOR_FIELDS), weight=1)

        ttk.Label(container, text="音频文件").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=(0, 10))
        ttk.Entry(container, textvariable=self.tag_file_var).grid(row=0, column=1, sticky="ew", pady=(0, 10))
        ttk.Button(container, text="选择文件", command=self._choose_audio_file).grid(
            row=0,
            column=2,
            sticky="e",
            padx=(12, 0),
            pady=(0, 10),
        )

        action_bar = ttk.Frame(container)
        action_bar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 10))
        action_bar.columnconfigure(0, weight=1)

        ttk.Button(action_bar, text="读取信息", command=self._load_selected_audio_tags).grid(row=0, column=1, sticky="e")
        ttk.Button(action_bar, text="保存信息", command=self._save_selected_audio_tags).grid(
            row=0,
            column=2,
            sticky="e",
            padx=(10, 0),
        )
        ttk.Button(action_bar, text="按文件名填充", command=self._fill_from_filename).grid(
            row=0,
            column=3,
            sticky="e",
            padx=(10, 0),
        )
        ttk.Button(action_bar, text="清空字段", command=self._clear_metadata_fields).grid(
            row=0,
            column=4,
            sticky="e",
            padx=(10, 0),
        )
        ttk.Button(action_bar, text="打开所在目录", command=self._open_audio_folder).grid(
            row=0,
            column=5,
            sticky="e",
            padx=(10, 0),
        )

        ttk.Label(
            container,
            text="网易云本地音乐通常会读取文件内嵌的歌曲名、歌手、专辑和封面。修改后重新扫描本地音乐即可看到变化。",
        ).grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 10))

        ttk.Label(container, textvariable=self.tag_status_var).grid(row=3, column=0, columnspan=3, sticky="w", pady=(0, 8))
        ttk.Label(container, textvariable=self.file_info_var).grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 12))

        ttk.Separator(container, orient="horizontal").grid(row=5, column=0, columnspan=3, sticky="ew", pady=(0, 12))

        ttk.Label(container, text="封面图片").grid(row=6, column=0, sticky="w", padx=(0, 12), pady=(0, 8))
        ttk.Entry(container, textvariable=self.cover_file_var).grid(row=6, column=1, sticky="ew", pady=(0, 8))
        ttk.Button(container, text="选择封面", command=self._choose_cover_file).grid(
            row=6,
            column=2,
            sticky="e",
            padx=(12, 0),
            pady=(0, 8),
        )

        cover_actions = ttk.Frame(container)
        cover_actions.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        cover_actions.columnconfigure(0, weight=1)

        ttk.Button(cover_actions, text="移除当前封面", command=self._mark_cover_for_removal).grid(
            row=0,
            column=1,
            sticky="e",
        )
        ttk.Button(cover_actions, text="清除待选封面", command=self._clear_cover_selection).grid(
            row=0,
            column=2,
            sticky="e",
            padx=(10, 0),
        )
        ttk.Button(cover_actions, text="打开封面文件", command=self._open_cover_file).grid(
            row=0,
            column=3,
            sticky="e",
            padx=(10, 0),
        )
        ttk.Button(cover_actions, text="导出当前封面", command=self._export_current_cover).grid(
            row=0,
            column=4,
            sticky="e",
            padx=(10, 0),
        )

        ttk.Label(container, textvariable=self.cover_status_var).grid(row=8, column=0, columnspan=3, sticky="w", pady=(0, 12))

        ttk.Label(
            container,
            text="支持给 MP3 / WAV / FLAC 写入 JPG 或 PNG 封面；不选择新图时，保存会保留当前封面。",
        ).grid(row=9, column=1, columnspan=2, sticky="w", pady=(0, 10))

        base_row = 10
        for index, (field_name, label) in enumerate(EDITOR_FIELDS):
            row = base_row + index
            ttk.Label(container, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=(0, 8))
            ttk.Entry(container, textvariable=self.tag_vars[field_name]).grid(row=row, column=1, columnspan=2, sticky="ew", pady=(0, 8))

    def _choose_output_dir(self) -> None:
        selected = filedialog.askdirectory(initialdir=self.output_var.get() or str(Path.cwd()))
        if selected:
            self.output_var.set(selected)

    def _open_output_dir(self) -> None:
        output_dir = Path(self.output_var.get()).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(output_dir)

    def _start_download(self) -> None:
        if self.is_downloading:
            return

        url = self.url_var.get().strip()
        if not url:
            messagebox.showerror("缺少链接", "请输入要下载的视频链接。")
            return

        output_dir = Path(self.output_var.get().strip() or Path.cwd() / "downloads").expanduser()
        audio_fmt = FORMAT_OPTIONS[self.format_var.get()]

        self.progress["value"] = 0
        self.status_var.set("准备下载...")
        self._append_log("")
        self._append_log(f"任务开始: {url}")
        self._set_downloading_state(True)

        self.worker_thread = threading.Thread(
            target=self._download_worker,
            args=(url, output_dir, audio_fmt),
            daemon=True,
        )
        self.worker_thread.start()

    def _download_worker(self, url: str, output_dir: Path, audio_fmt: str | None) -> None:
        try:
            result = download(
                url,
                output_dir,
                audio_fmt,
                message_callback=self._queue_message,
                progress_callback=self._queue_progress,
            )
            self.event_queue.put({"type": "done", "path": str(result) if result else str(output_dir)})
        except Exception as exc:
            self.event_queue.put({"type": "error", "message": str(exc)})

    def _choose_audio_file(self) -> None:
        selected = filedialog.askopenfilename(initialdir=self._editor_initial_dir(), filetypes=AUDIO_FILE_TYPES)
        if not selected:
            return
        self.tag_file_var.set(selected)
        self.tag_status_var.set("已选择文件，点击“读取信息”查看当前标签。")
        self._reset_cover_staging()
        self._refresh_audio_file_info(selected)

    def _choose_cover_file(self) -> None:
        selected = filedialog.askopenfilename(initialdir=self._cover_initial_dir(), filetypes=IMAGE_FILE_TYPES)
        if not selected:
            return
        self.cover_file_var.set(selected)
        self.remove_cover_on_save = False
        self._refresh_cover_status()

    def _cover_initial_dir(self) -> str:
        current = self.cover_file_var.get().strip()
        if current:
            return str(Path(current).expanduser().parent)
        return self._editor_initial_dir()

    def _editor_initial_dir(self) -> str:
        current = self.tag_file_var.get().strip()
        if current:
            return str(Path(current).expanduser().parent)
        output_dir = self.output_var.get().strip()
        if output_dir:
            return str(Path(output_dir).expanduser())
        return str(Path.cwd())

    def _load_selected_audio_tags(self) -> None:
        file_path = self.tag_file_var.get().strip()
        if not file_path:
            messagebox.showerror("缺少文件", "请先选择一个音频文件。")
            return

        try:
            metadata = load_audio_metadata(file_path)
            file_info = get_audio_file_info(file_path)
        except Exception as exc:
            self.tag_status_var.set("读取失败")
            messagebox.showerror("读取失败", str(exc))
            return

        self.loaded_file_info = file_info
        self._apply_audio_metadata(metadata)
        self._reset_cover_staging()
        self._refresh_audio_file_info(file_path)
        self._refresh_cover_status()
        self.tag_status_var.set("已读取标签信息，可以直接修改、替换封面或移除封面后保存。")

    def _save_selected_audio_tags(self) -> None:
        file_path = self.tag_file_var.get().strip()
        if not file_path:
            messagebox.showerror("缺少文件", "请先选择一个音频文件。")
            return

        metadata = AudioMetadata(
            title=self.tag_vars["title"].get(),
            artist=self.tag_vars["artist"].get(),
            album=self.tag_vars["album"].get(),
            album_artist=self.tag_vars["album_artist"].get(),
            track_number=self.tag_vars["track_number"].get(),
            year=self.tag_vars["year"].get(),
            genre=self.tag_vars["genre"].get(),
            comment=self.tag_vars["comment"].get(),
        )

        cover_path = self.cover_file_var.get().strip() or None
        try:
            save_audio_metadata(
                file_path,
                metadata,
                cover_image_path=cover_path,
                remove_cover=self.remove_cover_on_save,
            )
            file_info = get_audio_file_info(file_path)
        except Exception as exc:
            self.tag_status_var.set("保存失败")
            messagebox.showerror("保存失败", str(exc))
            return

        self.loaded_file_info = file_info
        self._reset_cover_staging()
        self._refresh_audio_file_info(file_path)
        self._refresh_cover_status()
        self.tag_status_var.set("标签和封面已保存。网易云重新扫描本地音乐后应能显示新的歌曲信息。")
        messagebox.showinfo("保存完成", "歌曲信息已经写入文件。")

    def _open_audio_folder(self) -> None:
        file_path = self.tag_file_var.get().strip()
        if not file_path:
            messagebox.showerror("缺少文件", "请先选择一个音频文件。")
            return
        os.startfile(Path(file_path).expanduser().parent)

    def _open_cover_file(self) -> None:
        cover_path = self.cover_file_var.get().strip()
        if not cover_path:
            messagebox.showerror("缺少封面", "当前没有待写入的封面文件。")
            return
        os.startfile(Path(cover_path).expanduser())

    def _export_current_cover(self) -> None:
        file_path = self.tag_file_var.get().strip()
        if not file_path:
            messagebox.showerror("缺少文件", "请先选择一个音频文件。")
            return

        selected = filedialog.asksaveasfilename(
            initialdir=self._editor_initial_dir(),
            initialfile=f"{Path(file_path).stem}-cover",
            filetypes=IMAGE_FILE_TYPES,
            defaultextension=".jpg",
        )
        if not selected:
            return

        try:
            saved_path = export_embedded_cover(file_path, selected)
        except Exception as exc:
            self.tag_status_var.set("导出封面失败")
            messagebox.showerror("导出封面失败", str(exc))
            return

        self.tag_status_var.set(f"已导出当前封面: {saved_path.name}")
        messagebox.showinfo("导出完成", f"封面已导出到:\n{saved_path}")

    def _mark_cover_for_removal(self) -> None:
        self.cover_file_var.set("")
        self.remove_cover_on_save = True
        self._refresh_cover_status()

    def _clear_cover_selection(self) -> None:
        self.cover_file_var.set("")
        self.remove_cover_on_save = False
        self._refresh_cover_status()

    def _fill_from_filename(self) -> None:
        file_path = self.tag_file_var.get().strip()
        if not file_path:
            messagebox.showerror("缺少文件", "请先选择一个音频文件。")
            return

        stem = Path(file_path).stem.strip()
        for separator in (" - ", " – ", " — ", "_-_"):
            if separator in stem:
                artist, title = stem.split(separator, 1)
                if not self.tag_vars["artist"].get().strip():
                    self.tag_vars["artist"].set(artist.strip())
                if not self.tag_vars["title"].get().strip():
                    self.tag_vars["title"].set(title.strip())
                self.tag_status_var.set("已按文件名尝试填充歌手和歌曲名。")
                return

        if not self.tag_vars["title"].get().strip():
            self.tag_vars["title"].set(stem)
        self.tag_status_var.set("文件名中未识别出歌手分隔符，已将文件名填到歌曲名。")

    def _clear_metadata_fields(self) -> None:
        for variable in self.tag_vars.values():
            variable.set("")
        self.tag_status_var.set("已清空文本标签字段，封面设置保持不变。")

    def _apply_audio_metadata(self, metadata: AudioMetadata) -> None:
        for field_name, _ in EDITOR_FIELDS:
            self.tag_vars[field_name].set(getattr(metadata, field_name))

    def _refresh_audio_file_info(self, file_path: str) -> None:
        try:
            file_info = get_audio_file_info(file_path)
        except Exception:
            self.file_info_var.set("文件信息: 无法读取")
            return

        self.loaded_file_info = file_info
        duration_text = self._format_duration(file_info.duration_seconds)
        size_text = self._format_size(file_info.size_bytes)
        cover_text = f"有 ({file_info.cover_mime})" if file_info.has_cover else "无"
        self.file_info_var.set(
            f"文件信息: 格式 {file_info.format_name} | 时长 {duration_text} | 大小 {size_text} | 当前封面 {cover_text}"
        )

    def _refresh_cover_status(self) -> None:
        if self.cover_file_var.get().strip():
            cover_name = Path(self.cover_file_var.get()).name
            self.cover_status_var.set(f"封面状态: 保存时将写入新封面 {cover_name}")
            return
        if self.remove_cover_on_save:
            self.cover_status_var.set("封面状态: 保存时将删除当前封面")
            return
        if self.loaded_file_info and self.loaded_file_info.has_cover:
            self.cover_status_var.set(f"封面状态: 当前文件已嵌入封面 ({self.loaded_file_info.cover_mime})")
            return
        self.cover_status_var.set("封面状态: 当前文件没有封面；保存时若不选图，将保持无封面")

    def _reset_cover_staging(self) -> None:
        self.cover_file_var.set("")
        self.remove_cover_on_save = False
        self._refresh_cover_status()

    def _format_duration(self, seconds: float) -> str:
        total = int(round(seconds))
        minutes, secs = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def _format_size(self, size_bytes: int) -> str:
        size = float(size_bytes)
        units = ["B", "KB", "MB", "GB"]
        unit = units[0]
        for unit in units:
            if size < 1024 or unit == units[-1]:
                break
            size /= 1024
        return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} {unit}"

    def _queue_message(self, message: str) -> None:
        self.event_queue.put({"type": "log", "message": message})

    def _queue_progress(self, event: dict) -> None:
        self.event_queue.put({"type": "progress", "event": event})

    def _process_events(self) -> None:
        while True:
            try:
                item = self.event_queue.get_nowait()
            except queue.Empty:
                break

            item_type = item.get("type")
            if item_type == "log":
                self._append_log(item["message"])
            elif item_type == "progress":
                self._handle_progress(item["event"])
            elif item_type == "done":
                self._set_downloading_state(False)
                self.progress["value"] = 100
                self.status_var.set("下载完成")
                self._handle_downloaded_file(item["path"])
                messagebox.showinfo("完成", f"文件已输出到:\n{item['path']}")
            elif item_type == "error":
                self._set_downloading_state(False)
                self.status_var.set("下载失败")
                self._append_log(f"错误: {item['message']}")
                messagebox.showerror("下载失败", item["message"])

        self.after(100, self._process_events)

    def _handle_downloaded_file(self, file_path: str) -> None:
        path = Path(file_path)
        if path.suffix.lower() not in AUDIO_SUFFIXES:
            return
        self.tag_file_var.set(str(path))
        self.notebook.select(self.editor_tab)
        self.tag_status_var.set("已自动选中刚下载的音频文件，可继续编辑歌曲信息和封面。")
        self._refresh_audio_file_info(str(path))

    def _handle_progress(self, event: dict) -> None:
        status = event.get("status")
        if status == "downloading":
            percent = event.get("percent")
            speed = (event.get("speed") or 0) / 1024 / 1024
            if percent is not None:
                self.progress["value"] = percent
                self.status_var.set(f"下载中... {percent:5.1f}%  {speed:.1f} MB/s")
            else:
                self.status_var.set("下载中...")
        elif status == "processing":
            self.progress["value"] = 100
            self.status_var.set("下载完成，正在转换...")
        elif status == "completed":
            self.progress["value"] = 100
        elif status == "error":
            self.status_var.set("下载失败")

    def _set_downloading_state(self, downloading: bool) -> None:
        self.is_downloading = downloading
        button_state = "disabled" if downloading else "normal"
        entry_state = "disabled" if downloading else "normal"
        combo_state = "disabled" if downloading else "readonly"

        self.start_button.configure(state=button_state)
        self.format_box.configure(state=combo_state)

        for child in self.download_tab.winfo_children():
            self._update_child_state(child, entry_state, button_state)

        self.start_button.configure(state=button_state)
        self.format_box.configure(state=combo_state)

    def _update_child_state(self, widget: tk.Misc, entry_state: str, button_state: str) -> None:
        for child in widget.winfo_children():
            if child is self.start_button or child is self.format_box:
                continue
            if isinstance(child, ttk.Entry):
                child.configure(state=entry_state)
            elif isinstance(child, ttk.Button):
                child.configure(state=button_state)
            self._update_child_state(child, entry_state, button_state)

    def _append_log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self.is_downloading:
            should_close = messagebox.askyesno("正在下载", "下载仍在进行中，确定要退出吗？")
            if not should_close:
                return
        self.destroy()


def main() -> None:
    app = DownloaderApp()
    app.mainloop()


if __name__ == "__main__":
    main()
