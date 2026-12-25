"""Build web/map_route.json: where the tracked lines run on the ground.

The Map view of the Live page draws these lines over an OpenStreetMap background and places
each segment along them (web/assets/src/js/lib/map.js). The geometry is taken
from OpenStreetMap, so it only needs rebuilding if the tracked area grows.

    pip install osmium
    curl -LO https://download.geofabrik.de/europe/united-kingdom/england/northamptonshire-latest.osm.pbf
    curl -LO https://download.geofabrik.de/europe/united-kingdom/england/leicestershire-latest.osm.pbf
    python tools/make_map_route.py northamptonshire-latest.osm.pbf leicestershire-latest.osm.pbf

Market Harborough is just inside Leicestershire, hence the two files.
Map data (c) OpenStreetMap contributors, ODbL.
"""
import heapq
import json
import math
import sys
from pathlib import Path

import osmium

OUT = Path(__file__).resolve().parent.parent / "web" / "map_route.json"

# Engineer's line references of the lines we track: the Midland Main Line
# through Wellingborough, Kettering and Market Harborough, and the line that
# leaves it north of Kettering for Corby.
LINE_REFS = {"WYM", "SPC2", "SPC3", "GSM1"}
BBOX = (52.20, -1.00, 52.56, -0.60)  # south, west, north, east

# How far the lines are drawn beyond the outermost stations, in metres. The
# segments out there (two south of Wellingborough, one north of Market
# Harborough and of Corby) are spread over this.
SOUTH_OF_WELLINGBOROUGH = 3000
NORTH_OF_MARKET_HARBOROUGH = 1500
NORTH_OF_CORBY = 1500

# Miles from St Pancras, as in train_info.py. Desborough's station closed in
# 1968, so it is placed by mileage between its neighbours.
MILES = {"Kettering": 72.0, "Desborough": 77.7, "Market Harborough": 82.9}

CROSSOVER_PENALTY = 3  # keeps a path on one track unless it has to cross
SIMPLIFY_METRES = 3
# The Corby line counts as its own once it is this far from the main line.
BRANCH_CLEAR_METRES = 30


def metres(a, b):
	"""Distance between two (lat, lon) points; fine over a few miles."""
	x = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
	y = math.radians(b[0] - a[0])
	return 6371000 * math.hypot(x, y)


class Rails(osmium.SimpleHandler):
	def __init__(self):
		super().__init__()
		self.where = {}  # node id -> (lat, lon)
		self.edges = {}  # node id -> {node id: cost}
		self.stations = {}

	def node(self, n):
		if n.tags.get("railway") == "station" and n.tags.get("name"):
			self.stations[n.tags["name"]] = (n.location.lat, n.location.lon)

	def way(self, w):
		if w.tags.get("railway") != "rail":
			return
		crossover = w.tags.get("service") == "crossover"
		if w.tags.get("ref") not in LINE_REFS and not crossover:
			return
		if w.tags.get("service") and not crossover:
			return
		points = [(n.ref, (n.location.lat, n.location.lon)) for n in w.nodes if n.location.valid()]
		if not any(BBOX[0] <= p[0] <= BBOX[2] and BBOX[1] <= p[1] <= BBOX[3] for _, p in points):
			return
		for (a, pa), (b, pb) in zip(points, points[1:]):
			self.where[a], self.where[b] = pa, pb
			cost = metres(pa, pb) * (CROSSOVER_PENALTY if crossover else 1)
			self.edges.setdefault(a, {})[b] = cost
			self.edges.setdefault(b, {})[a] = cost


def distances(rails, start):
	dist, prev = {start: 0.0}, {}
	queue = [(0.0, start)]
	while queue:
		d, node = heapq.heappop(queue)
		if d > dist[node]:
			continue
		for other, cost in rails.edges[node].items():
			if d + cost < dist.get(other, math.inf):
				dist[other], prev[other] = d + cost, node
				heapq.heappush(queue, (d + cost, other))
	return dist, prev


def path(prev, end):
	nodes = [end]
	while nodes[-1] in prev:
		nodes.append(prev[nodes[-1]])
	return nodes[::-1]


def nearest_node(rails, point):
	return min(rails.where, key=lambda n: metres(rails.where[n], point))


def along(line):
	"""Running distance in metres at each point of a line."""
	total = [0.0]
	for a, b in zip(line, line[1:]):
		total.append(total[-1] + metres(a, b))
	return total


def point_at(line, distance):
	total = along(line)
	for i in range(1, len(line)):
		if total[i] >= distance:
			span = total[i] - total[i - 1] or 1
			t = (distance - total[i - 1]) / span
			return (line[i - 1][0] + t * (line[i][0] - line[i - 1][0]), line[i - 1][1] + t * (line[i][1] - line[i - 1][1]))
	return line[-1]


def cut(line, start, end):
	"""The part of a line between two distances along it."""
	total = along(line)
	inside = [p for p, d in zip(line, total) if start < d < end]
	return [point_at(line, max(start, 0))] + inside + [point_at(line, min(end, total[-1]))]


def project(line, point):
	"""(distance along the line, distance off it) of the nearest spot on the line."""
	total = along(line)
	best = (0.0, math.inf)
	for i in range(1, len(line)):
		a, b = line[i - 1], line[i]
		scale = math.cos(math.radians(a[0]))
		ax, ay, bx, by = a[1] * scale, a[0], b[1] * scale, b[0]
		px, py = point[1] * scale, point[0]
		length2 = (bx - ax) ** 2 + (by - ay) ** 2
		t = 0 if not length2 else max(0, min(1, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / length2))
		spot = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
		off = metres(spot, point)
		if off < best[1]:
			best = (total[i - 1] + t * (total[i] - total[i - 1]), off)
	return best


def simplify(line, tolerance):
	"""Douglas-Peucker: drop points that sit within `tolerance` metres of the line without them."""
	if len(line) < 3:
		return line
	keep = [False] * len(line)
	keep[0] = keep[-1] = True
	stack = [(0, len(line) - 1)]
	while stack:
		first, last = stack.pop()
		worst, index = 0.0, None
		for i in range(first + 1, last):
			off = project([line[first], line[last]], line[i])[1]
			if off > worst:
				worst, index = off, i
		if index is not None and worst > tolerance:
			keep[index] = True
			stack += [(first, index), (index, last)]
	return [p for p, k in zip(line, keep) if k]


def rounded(line):
	return [[round(lat, 5), round(lon, 5)] for lat, lon in line]


def main():
	rails = Rails()
	for source in sys.argv[1:]:
		rails.apply_file(source, locations=True)
	if not rails.edges:
		sys.exit("No track found. Pass the .osm.pbf files named at the top of this script.")
	station = rails.stations

	# Paths between the far corners of the area, then cut back to the stretch
	# we track: the main line runs off to the west beyond Market Harborough,
	# the Corby line to the north.
	# A few stray bits of track aren't joined to the rest, so only look at
	# what can be reached from Kettering.
	joined, _ = distances(rails, nearest_node(rails, station["Kettering"]))
	south = min(joined, key=lambda n: rails.where[n][0])
	west = min(joined, key=lambda n: rails.where[n][1])
	north = max((n for n in joined if rails.where[n][1] > station["Corby"][1] - 0.05), key=lambda n: rails.where[n][0])

	_, prev = distances(rails, south)
	main_line = [rails.where[n] for n in path(prev, west)]
	main_line = cut(
		main_line,
		project(main_line, station["Wellingborough"])[0] - SOUTH_OF_WELLINGBOROUGH,
		project(main_line, station["Market Harborough"])[0] + NORTH_OF_MARKET_HARBOROUGH,
	)
	to_corby = [rails.where[n] for n in path(prev, north)]
	to_corby = cut(to_corby, project(to_corby, station["Kettering"])[0], project(to_corby, station["Corby"])[0] + NORTH_OF_CORBY)

	# The Corby line shares the main line's formation as far as the junction
	# north of Kettering. Keep only what is its own, starting on the main line.
	clear = next(i for i, p in enumerate(to_corby) if project(main_line, p)[1] > BRANCH_CLEAR_METRES)
	junction = project(main_line, to_corby[clear - 1])[0]
	branch = [point_at(main_line, junction)] + to_corby[clear:]

	places = {}
	for name in ("Wellingborough", "Kettering", "Market Harborough"):
		at, off = project(main_line, station[name])
		places[name] = point_at(main_line, at)
		print(f"{name}: {at / 1609.344:.2f} miles along, station {off:.0f} m from the line")
	kettering = project(main_line, station["Kettering"])[0]
	harborough = project(main_line, station["Market Harborough"])[0]
	share = (MILES["Desborough"] - MILES["Kettering"]) / (MILES["Market Harborough"] - MILES["Kettering"])
	places["Desborough"] = point_at(main_line, kettering + share * (harborough - kettering))
	at, off = project(branch, station["Corby"])
	places["Corby"] = point_at(branch, at)
	print(f"Corby: {(junction + at - kettering) / 1609.344:.2f} miles from Kettering, station {off:.0f} m from the line")
	print(f"Kettering to Market Harborough: {(harborough - kettering) / 1609.344:.2f} miles (booked mileage {MILES['Market Harborough'] - MILES['Kettering']:.1f})")
	print(f"Junction for Corby: {(junction - kettering) / 1609.344:.2f} miles north of Kettering")
	print("Desborough:", [round(v, 5) for v in places["Desborough"]])

	out = {
		"source": "Track geometry from OpenStreetMap (ODbL), built by tools/make_map_route.py",
		"main": rounded(simplify(main_line, SIMPLIFY_METRES)),
		"branch": rounded(simplify(branch, SIMPLIFY_METRES)),
		"places": {name: rounded([p])[0] for name, p in places.items()},
	}
	OUT.write_text(json.dumps(out, separators=(",", ":")) + "\n")
	print(f"{OUT.name}: {len(out['main'])} + {len(out['branch'])} points, {OUT.stat().st_size} bytes")


if __name__ == "__main__":
	main()
