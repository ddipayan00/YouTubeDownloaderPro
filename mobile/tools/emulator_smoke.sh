#!/usr/bin/env bash
# Smoke-test the APK on an Android emulator (CI runs this on a booted emulator).
#
#   mobile/tools/emulator_smoke.sh app.apk out-dir
#
# 1. Installs the APK and starts it with --self-test, which writes to shared
#    storage and merges the short H.264 + AAC clips it ships with, using
#    MediaMuxer. Fails if the app does not report "YTDPRO SELFTEST OK" in logcat.
# 2. Shares a YouTube link into the app, as the YouTube app's share sheet does,
#    then taps Download. YouTube often refuses data-centre IPs, so this part
#    only records screenshots and logcat; it never fails the job.
set -euo pipefail

APK=$1
OUT=$2
PKG=com.ddipayan00.youtubedownloaderpro
ACTIVITY=$PKG/org.beeware.android.MainActivity
mkdir -p "$OUT"

shot() { adb exec-out screencap -p > "$OUT/$1.png" || true; }

tap_text() {  # tap the first on-screen element whose text is $1
    adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1 || return 1
    adb pull /sdcard/ui.xml "$OUT/ui.xml" >/dev/null 2>&1 || return 1
    local point
    point=$(python3 - "$OUT/ui.xml" "$1" <<'PY'
import re, sys
xml, text = open(sys.argv[1], encoding="utf-8").read(), sys.argv[2]
for node in re.finditer(r"<node [^>]*>", xml):
    tag = node.group(0)
    if f'text="{text}"' in tag:
        x1, y1, x2, y2 = map(int, re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag).groups())
        print((x1 + x2) // 2, (y1 + y2) // 2)
        break
PY
    )
    [ -n "$point" ] && adb shell input tap $point
}

echo "::group::Install"
adb install -r "$APK"
echo "::endgroup::"

echo "::group::Self-test"
adb logcat -c
adb shell am start -W -n "$ACTIVITY" --es org.beeware.ARGV "'[\"--self-test\"]'"
for _ in $(seq 1 90); do
    adb logcat -d | grep -qE "YTDPRO SELFTEST (OK|FAILED)" && break
    sleep 2
done
sleep 3
shot 01-started
adb logcat -d > "$OUT/logcat-selftest.txt"
grep -E "YTDPRO SELFTEST|Traceback|Error" "$OUT/logcat-selftest.txt" | head -n 40 || true
echo "::endgroup::"
if ! grep -q "YTDPRO SELFTEST OK" "$OUT/logcat-selftest.txt"; then
    echo "::error::The app's self-test did not pass on the emulator."
    exit 1
fi

echo "::group::Share a link and download (informational)"
adb shell am force-stop "$PKG"
adb logcat -c
adb shell am start -W -a android.intent.action.SEND -t text/plain \
    --es android.intent.extra.TEXT "'Me at the zoo https://www.youtube.com/watch?v=jNQXAC9IVRw'" \
    -n "$ACTIVITY" || true
sleep 30
shot 02-shared-link
tap_text "Download" || echo "Download button not found"
sleep 60
shot 03-downloading
adb shell ls -la "/sdcard/Download/YouTube Downloader Pro/" || true
adb logcat -d > "$OUT/logcat-share.txt"
grep -E "python|Traceback|Error" "$OUT/logcat-share.txt" | tail -n 30 || true
echo "::endgroup::"
