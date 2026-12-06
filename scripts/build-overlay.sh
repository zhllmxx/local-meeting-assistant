#!/bin/zsh
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd)"
bundle="$project_root/output/会议悬浮窗.app"
contents="$bundle/Contents"
mkdir -p "$contents/MacOS"

/usr/bin/swiftc -O -parse-as-library -target "$(uname -m)-apple-macosx14.0" \
  "$project_root/bin/meeting-overlay.swift" "$project_root/bin/meeting-review.swift" -o "$contents/MacOS/MeetingOverlay"

cat > "$contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "https://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>com.local-meeting-assistant.overlay</string>
  <key>CFBundleExecutable</key><string>MeetingOverlay</string>
  <key>CFBundleName</key><string>会议悬浮窗</string>
  <key>CFBundleDisplayName</key><string>会议悬浮窗</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST

/usr/bin/codesign --force --sign - "$bundle"
if [[ "${1:-}" == "--open" ]]; then
  open "$bundle"
fi
printf '%s\n' "$bundle"
