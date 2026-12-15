#!/bin/sh
# Copies into the bundle being built the things that are kept elsewhere in the
# repo, so each has one home: the Doto font (android/), and for the app the
# segment layout (web/), the icon (web/) and the broker details (.env).
# Run by the "Embed board files" build phase of both targets.
set -eu

ROOT="$SRCROOT/.."
OUT="$TARGET_BUILD_DIR/$UNLOCALIZED_RESOURCES_FOLDER_PATH"
mkdir -p "$OUT"

cp "$ROOT/android/app/src/main/assets/doto.ttf" "$OUT/doto.ttf"
cp "$ROOT/android/app/src/main/assets/doto-OFL.txt" "$OUT/doto-OFL.txt"

[ "${1:-}" = app ] || exit 0

cp "$ROOT/web/segments.json" "$OUT/segments.json"

# The app's icon is the 512-pixel one the Unraid page uses.
# Built in a temporary folder: the build's sandbox lets a script write only
# there and to the files it has declared.
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
ICONS="$WORK/AppIcon.iconset"
mkdir "$ICONS"
for size in 16 32 128 256; do
	sips -z "$size" "$size" "$ROOT/web/icon.png" --out "$ICONS/icon_${size}x${size}.png" >/dev/null
	double=$((size * 2))
	sips -z "$double" "$double" "$ROOT/web/icon.png" --out "$ICONS/icon_${size}x${size}@2x.png" >/dev/null
done
cp "$ROOT/web/icon.png" "$ICONS/icon_512x512.png"
iconutil -c icns "$ICONS" -o "$OUT/AppIcon.icns"

# The broker details, read as the Android build reads them: the last KEY=value
# line wins and quotes round the value are dropped.
value() {
	sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$ROOT/.env" | tail -1 |
		sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}
PLIST="$OUT/Broker.plist"
PORT=$(value MQTT_PORT)
rm -f "$PLIST"
plutil -create xml1 "$PLIST"
plutil -insert host -string "$(value MQTT_HOST)" "$PLIST"
plutil -insert port -integer "${PORT:-1883}" "$PLIST"
plutil -insert username -string "$(value MQTT_USERNAME)" "$PLIST"
plutil -insert password -string "$(value MQTT_PASSWORD)" "$PLIST"
