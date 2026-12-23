#!/bin/sh
# Builds Train Tracker and puts it in /Applications (or the folder given).
#
# Only one copy of the app may exist: with two, macOS can load the menu bar
# board from the wrong one and then takes the board down. So the copy the
# build leaves behind is removed, and a running app is stopped first.
set -eu
cd "$(dirname "$0")"

DEST="${1:-/Applications}/TrainTracker.app"
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

xcodebuild -project TrainTracker.xcodeproj -scheme TrainTracker -configuration Release -derivedDataPath build -destination 'generic/platform=macOS' -quiet build

# Stopped, not quit: the board stays in the menu bar and the new copy takes it over.
pkill -x TrainTracker || true
pkill -f 'TrainTracker.app/Contents/PlugIns/BoardActivity.appex' || true

BUILT="$PWD/build/Build/Products/Release/TrainTracker.app"
rm -rf "$DEST"
mv "$BUILT" "$DEST"
# The build registered the app where it was built, and moving it doesn't undo
# that. Left there, macOS can't tell which app the board belongs to and stops
# drawing it.
"$LSREGISTER" -u "$BUILT" >/dev/null 2>&1 || true
for old in build/Build/Products/*/TrainTracker.app build/Build/Products/*/BoardActivity.appex; do
	[ -e "$old" ] || continue
	"$LSREGISTER" -u "$old" >/dev/null 2>&1 || true
done
rm -rf build/Build/Products
"$LSREGISTER" -f "$DEST"

open "$DEST"
echo "Installed $DEST"
