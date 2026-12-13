import json
from pathlib import Path

# Single source of truth for the segment layout, shared with the web UI
# (web/assets/src/js/lib/tracker.js fetches the same file). Each line is a list of
# segments; each segment is the list of TD signal berths it covers.
SEGMENTS_FILE = Path(__file__).parent / "web" / "segments.json"


def load_lines(path: Path = SEGMENTS_FILE) -> dict[str, list[list[str]]]:
	with open(path, encoding="utf-8") as f:
		return json.load(f)


def make_segments(path: Path = SEGMENTS_FILE) -> dict[str, dict]:
	"""SEG00, SEG01, ... numbered in file order across all lines."""
	segment_map = {}
	segment_count = 0

	for name, segments in load_lines(path).items():
		for signals in segments:
			segment_map[f"SEG{segment_count:02}"] = {
				"name": name,
				"signals": list(signals),
				"trains": [],
			}
			segment_count += 1

	return segment_map


def main():
	print("SEGMENT MAP:")
	print(json.dumps(make_segments(), indent=2))


if __name__ == "__main__":
	main()
