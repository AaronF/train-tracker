"""Draws the app's dot-matrix icons.

Run from android/:  python3 make_icons.py app/src/main/res <folder for preview SVGs>
"""
import sys
res, out = sys.argv[1], sys.argv[2]
AMBER, GREEN, OFF = "#ffb000", "#6ee03c", "#2e2508"

# A train seen head-on, as lit LEDs. X amber, G green (the lamps), . unlit.
BIG = """
..XXXXX..
.XXXXXXX.
.X.....X.
.X.....X.
.XXXXXXX.
.XGXXXGX.
.XXXXXXX.
..X...X..
.X.....X.
""".split()
SMALL = """
.XXXXX.
XXXXXXX
X.....X
X.....X
XXXXXXX
X.XXX.X
XXXXXXX
.X...X.
""".split()

def dots(grid, size, span, radius, top=None):
    n = len(grid[0]); pitch = span / n
    x0 = (size - span) / 2 + pitch / 2
    y0 = (top if top is not None else (size - pitch * len(grid)) / 2) + pitch / 2
    for r, row in enumerate(grid):
        for c, ch in enumerate(row):
            yield ch, x0 + c * pitch, y0 + r * pitch, radius

def circle(x, y, r):
    return f"M{x - r:.2f},{y:.2f}a{r:.2f},{r:.2f} 0,1 0,{2 * r:.2f} 0a{r:.2f},{r:.2f} 0,1 0,{-2 * r:.2f} 0z"

def vector(size, paths, comment):
    body = "\n".join(f'\t<path android:fillColor="{col}" android:pathData="{d}" />' for col, d in paths if d)
    return f'''<?xml version="1.0" encoding="utf-8"?>
<!-- {comment} Generated: edit the grid, not the path data. -->
<vector xmlns:android="http://schemas.android.com/apk/res/android"
	android:width="{size}dp"
	android:height="{size}dp"
	android:viewportWidth="{size}"
	android:viewportHeight="{size}">
{body}
</vector>
'''

def group(items, chars):
    return "".join(circle(x, y, r) for ch, x, y, r in items if ch in chars)

big = list(dots(BIG, 108, 50, 2.2))
open(f"{res}/drawable/ic_launcher_foreground.xml", "w").write(vector(108, [
    (OFF, group(big, ".")), (AMBER, group(big, "X")), (GREEN, group(big, "G"))],
    "A train head-on in dot-matrix LEDs, inside the adaptive icon's safe zone."))
open(f"{res}/drawable/ic_launcher_monochrome.xml", "w").write(vector(108, [
    ("#ffffff", group(big, "X"))], "The lit LEDs only, for themed icons."))
small = list(dots(SMALL, 24, 19.6, 1.15))
open(f"{res}/drawable/ic_stat_train.xml", "w").write(vector(24, [
    ("#ffffff", group(small, "X"))], "Status-bar icon: a train head-on in dot matrix."))

# Previews: the launcher icon under a circle mask, and the status icon enlarged.
def svg(size, bg, items, colours, clip):
    c = "".join(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r:.2f}" fill="{colours[ch]}"/>' for ch, x, y, r in items if ch in colours)
    shape = f'<circle cx="{size/2}" cy="{size/2}" r="{size*36/108}" fill="{bg}"/>' if clip else f'<rect width="{size}" height="{size}" fill="{bg}"/>'
    view = f"{size*18/108} {size*18/108} {size*72/108} {size*72/108}" if clip else f"0 0 {size} {size}"
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="{view}"><rect x="-99" y="-99" width="999" height="999" fill="#888"/>{shape}{c}</svg>'
open(f"{out}/launcher.svg", "w").write(svg(108, "#0a0a0a", big, {".": OFF, "X": AMBER, "G": GREEN}, True))
open(f"{out}/status.svg", "w").write(svg(24, "#222", small, {"X": "#fff"}, False))
