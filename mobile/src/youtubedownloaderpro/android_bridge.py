"""Android specifics, reached through Chaquopy's Java bridge.

Every function degrades to something sensible off Android (no merge, a folder
in the home directory), so the app can also be run on a desktop for testing.
"""

from __future__ import annotations

from pathlib import Path

try:
    from java import jarray, jclass  # type: ignore[import-not-found]

    ON_ANDROID = True
except ImportError:  # running on a desktop
    ON_ANDROID = False

FOLDER_NAME = "YouTube Downloader Pro"


def _activity():
    return jclass("org.beeware.android.MainActivity").singletonThis


def downloads_dir() -> Path:
    """Download/YouTube Downloader Pro in shared storage, where every file manager looks.

    Android 11+ lets an app create files in the shared Download folder without
    any permission. Older versions need a storage permission we do not ask for,
    so there the app's own folder (Android/data/<app>/files/Download) is used.
    """
    if not ON_ANDROID:
        return Path.home() / "Downloads" / FOLDER_NAME
    environment = jclass("android.os.Environment")
    shared = Path(
        str(environment.getExternalStoragePublicDirectory(environment.DIRECTORY_DOWNLOADS)
            .getAbsolutePath())
    ) / FOLDER_NAME
    try:
        shared.mkdir(parents=True, exist_ok=True)
        probe = shared / ".write-test"
        probe.write_bytes(b"")
        probe.unlink()
        return shared
    except OSError:
        private = _activity().getExternalFilesDir(environment.DIRECTORY_DOWNLOADS)
        return Path(str(private.getAbsolutePath()))


def friendly_path(path: Path) -> str:
    """Hide the /storage/emulated/0 prefix people never see in a file manager."""
    text = str(path)
    for prefix in ("/storage/emulated/0/", "/sdcard/"):
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def app_files_dir() -> Path:
    """The app's own folder in shared storage (Android/data/<app>/files)."""
    if not ON_ANDROID:
        return Path.home() / ".cache" / "youtube-downloader-pro"
    return Path(str(_activity().getExternalFilesDir(None).getAbsolutePath()))


def track_mimes(path: Path) -> list[str]:
    """The MIME type of every track in a media file, read the way players do."""
    extractor = jclass("android.media.MediaExtractor")()
    try:
        extractor.setDataSource(str(path))
        return [str(extractor.getTrackFormat(i).getString("mime"))
                for i in range(extractor.getTrackCount())]
    finally:
        extractor.release()


def can_merge() -> bool:
    return ON_ANDROID


def merge(video: Path, audio: Path, output: Path) -> None:
    """Interleave an MP4 video stream and an M4A audio stream into one MP4.

    MediaMuxer copies the compressed samples as they are, so this is fast and
    loses nothing; it accepts H.264 video and AAC audio in an MP4 container.
    """
    media_extractor = jclass("android.media.MediaExtractor")
    media_muxer = jclass("android.media.MediaMuxer")
    output_format = jclass("android.media.MediaMuxer$OutputFormat")
    buffer_info = jclass("android.media.MediaCodec$BufferInfo")
    byte_buffer = jclass("java.nio.ByteBuffer")

    muxer = media_muxer(str(output), output_format.MUXER_OUTPUT_MPEG_4)
    sources = []
    largest = 1 << 20
    try:
        for path, kind in ((video, "video/"), (audio, "audio/")):
            extractor = media_extractor()
            extractor.setDataSource(str(path))
            for track in range(extractor.getTrackCount()):
                fmt = extractor.getTrackFormat(track)
                if str(fmt.getString("mime")).startswith(kind):
                    extractor.selectTrack(track)
                    if fmt.containsKey("max-input-size"):
                        largest = max(largest, fmt.getInteger("max-input-size"))
                    sources.append([extractor, muxer.addTrack(fmt), True])
                    break
            else:
                extractor.release()
                raise RuntimeError(f"No {kind[:-1]} track in {path.name}.")

        muxer.start()
        buffer = byte_buffer.allocateDirect(largest)
        info = buffer_info()
        sync_flag = media_extractor.SAMPLE_FLAG_SYNC
        key_frame = jclass("android.media.MediaCodec").BUFFER_FLAG_KEY_FRAME
        # Write in timestamp order, taking the next sample from whichever
        # stream is behind, so players can stream the result smoothly.
        while True:
            live = [s for s in sources if s[2]]
            if not live:
                break
            current = min(live, key=lambda s: s[0].getSampleTime())
            extractor, track_index, _ = current
            size = extractor.readSampleData(buffer, 0)
            if size < 0:
                current[2] = False
                continue
            flags = key_frame if extractor.getSampleFlags() & sync_flag else 0
            info.set(0, size, extractor.getSampleTime(), flags)
            muxer.writeSampleData(track_index, buffer, info)
            extractor.advance()
        muxer.stop()
    finally:
        muxer.release()
        for extractor, _, _ in sources:
            extractor.release()


def keep_screen_on(on: bool) -> None:
    """Keep the screen awake while downloading: Android pauses apps that sleep."""
    if not ON_ANDROID:
        return
    try:
        flag = jclass("android.view.WindowManager$LayoutParams").FLAG_KEEP_SCREEN_ON
        window = _activity().getWindow()
        if on:
            window.addFlags(flag)
        else:
            window.clearFlags(flag)
    except Exception:
        pass


def add_to_media_library(path: Path) -> None:
    """Make the file show up in Gallery and music apps straight away."""
    if not ON_ANDROID:
        return
    try:
        scanner = jclass("android.media.MediaScannerConnection")
        string = jclass("java.lang.String")
        scanner.scanFile(_activity(), jarray(string)([str(path)]), None, None)
    except Exception:  # nice to have; the file is saved either way
        pass


def take_shared_text() -> str:
    """Text another app shared with us (e.g. a link from the YouTube app), once."""
    if not ON_ANDROID:
        return ""
    try:
        intent_class = jclass("android.content.Intent")
        activity = _activity()
        intent = activity.getIntent()
        if intent is None or intent.getAction() != intent_class.ACTION_SEND:
            return ""
        text = intent.getStringExtra(intent_class.EXTRA_TEXT) or ""
        # Consume it, so returning to the app does not load the same link again.
        activity.setIntent(intent_class(intent_class.ACTION_MAIN))
        return str(text)
    except Exception:
        return ""


def open_file(path: Path, mime: str) -> bool:
    """Open a saved file in the user's player. Returns False if nothing could."""
    if not ON_ANDROID:
        return False
    try:
        intent_class = jclass("android.content.Intent")
        uri_class = jclass("android.net.Uri")
        media_store = jclass("android.provider.MediaStore")
        resolver = _activity().getContentResolver()
        collection = (media_store.Audio.Media.EXTERNAL_CONTENT_URI if mime.startswith("audio")
                      else media_store.Video.Media.EXTERNAL_CONTENT_URI)
        string = jclass("java.lang.String")
        cursor = resolver.query(collection, jarray(string)(["_id"]), "_data=?",
                                jarray(string)([str(path)]), None)
        if cursor is None:
            return False
        try:
            if not cursor.moveToFirst():
                return False
            uri = uri_class.withAppendedPath(collection, str(cursor.getLong(0)))
        finally:
            cursor.close()
        intent = intent_class(intent_class.ACTION_VIEW)
        intent.setDataAndType(uri, mime)
        intent.addFlags(intent_class.FLAG_GRANT_READ_URI_PERMISSION)
        _activity().startActivity(intent)
        return True
    except Exception:
        return False
