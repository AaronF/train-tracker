// The trains drawn where they are on the ground: the Map view of the Live
// page. main.js makes it the first time the view is opened.
//
// web/map_route.json holds where the lines run (see tools/make_map_route.py).
// A train is only known to the signal section it is in, so each segment gets
// one spot on the line: the named places sit where they really are, and the
// segments between two places are spaced evenly between them. The picked
// train's line so far is lit in its colour.
import L from 'leaflet';
import { ROUTES, NO_STATION, el, locateSegments, service, running } from './tracker.js';

// Esri's grey canvas: land, water and the main roads. There is a light one and
// a dark one, to go with the page. Its town names are a separate layer, left
// out because the places on the line have signs of their own.
const TILES = 'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_{theme}_Gray_Base/MapServer/tile/{z}/{y}/{x}';
const TILE_CREDIT = 'Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors';

// A train marker is a block beside the track, as on the diagram, tied to a
// dot on the line at the train's spot. The block's size in pixels is needed
// to work out how far to stand it off the line; keep these in step with
// .map-train in main.css.
const MARKER = { width: 42, height: 20, point: 6 };
const TRACK_GAP = 5; // from the middle of the line to the nearest marker
const MARKER_GAP = 2; // between two markers side by side
const MOVE_MS = 1000; // how long a marker takes to slide to its next segment

// --- Geometry: lines are lists of [lat, lon] ---

const toRadians = (degrees) => (degrees * Math.PI) / 180;

const metres = (a, b) => {
	const x = toRadians(b[1] - a[1]) * Math.cos(toRadians((a[0] + b[0]) / 2));
	const y = toRadians(b[0] - a[0]);
	return 6371000 * Math.hypot(x, y);
};

// Running distance in metres at each point of a line.
const along = (line) => {
	const total = [0];
	for (let i = 1; i < line.length; i++) total.push(total[i - 1] + metres(line[i - 1], line[i]));
	return total;
};

// The spot a distance along a line, and the compass bearing the line is
// heading in there (0 north, 90 east).
const spotAt = (line, total, distance) => {
	let i = 1;
	while (i < line.length - 1 && total[i] < distance) i++;
	const [a, b] = [line[i - 1], line[i]];
	const t = Math.max(0, Math.min(1, (distance - total[i - 1]) / (total[i] - total[i - 1] || 1)));
	const east = (b[1] - a[1]) * Math.cos(toRadians(a[0]));
	return {
		at: [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])],
		bearing: (Math.atan2(east, b[0] - a[0]) * 180) / Math.PI,
	};
};

// The points of a line between two distances along it.
const stretch = (line, total, from, to) => {
	const [start, end] = from < to ? [from, to] : [to, from];
	return [spotAt(line, total, start).at, ...line.filter((_, i) => total[i] > start && total[i] < end), spotAt(line, total, end).at];
};

// How far along a line its nearest spot to a point is.
const distanceTo = (line, total, point) => {
	let best = { distance: 0, off: Infinity };
	const scale = Math.cos(toRadians(point[0]));
	for (let i = 1; i < line.length; i++) {
		const [a, b] = [line[i - 1], line[i]];
		const [dx, dy] = [(b[1] - a[1]) * scale, b[0] - a[0]];
		const length2 = dx * dx + dy * dy;
		const t = length2 ? Math.max(0, Math.min(1, (((point[1] - a[1]) * scale) * dx + (point[0] - a[0]) * dy) / length2)) : 0;
		const off = metres([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])], point);
		if (off < best.off) best = { distance: total[i - 1] + t * (total[i] - total[i - 1]), off };
	}
	return best.distance;
};

// How far along its line each segment of a track sits. `known` is the
// distance of each named place; a segment with no place takes an even share
// of the gap between the places either side. Beyond the outermost places the
// segments are spread over what is left of the line.
const spreadSegments = (placeAt, known, length) => {
	const anchors = [];
	placeAt.forEach((name, i) => {
		if (name && known[name] !== undefined) anchors.push({ i, distance: known[name] });
	});
	if (!anchors.length) return placeAt.map((_, i) => (length * (i + 0.5)) / placeAt.length);

	const [first, last] = [anchors[0], anchors[anchors.length - 1]];
	return placeAt.map((_, i) => {
		if (i <= first.i) return first.distance * (first.i ? i / first.i : 1);
		if (i >= last.i) {
			const after = placeAt.length - 1 - last.i;
			return last.distance + (after ? ((length - last.distance) * (i - last.i)) / after : 0);
		}
		const next = anchors.findIndex((anchor) => anchor.i >= i);
		const [before, after] = [anchors[next - 1], anchors[next]];
		return before.distance + ((after.distance - before.distance) * (i - before.i)) / (after.i - before.i);
	});
};

// --- Markers ---

// Which way a marker's point faces: the compass direction nearest to the way
// the train is heading.
const pointing = (bearing) => ['n', 'e', 's', 'w'][Math.round((((bearing % 360) + 360) % 360) / 90) % 4];

// Where a marker's middle sits relative to its spot on the line, in pixels.
// `slot` counts tracks out from the line: -1 the first on the left (facing
// north along the line), -2 the one beyond it, +1 and +2 on the right.
const standOff = (bearing, slot, point) => {
	const theta = toRadians(bearing);
	// Left of the direction (sin, -cos) on a screen, where y runs downwards.
	const [nx, ny] = [-Math.cos(theta), -Math.sin(theta)];
	const upright = point === 'n' || point === 's';
	const width = MARKER.width + (upright ? 0 : MARKER.point);
	const height = MARKER.height + (upright ? MARKER.point : 0);
	const half = (Math.abs(nx) * width + Math.abs(ny) * height) / 2;
	const out = TRACK_GAP + half + (Math.abs(slot) - 1) * (2 * half + MARKER_GAP);
	const side = slot < 0 ? 1 : -1;
	return [side * nx * out, side * ny * out];
};

// Draws the map in `node`. `onPick(key)` is called when a train is clicked.
// Returns { render(trains, picked), showAll(), resize() }, or throws if the line can't be loaded.
export const createMap = async (node, { layout, idsByLine }, onPick) => {
	const response = await fetch('map_route.json', { cache: 'no-cache' });
	if (!response.ok) throw new Error(`HTTP ${response.status}`);
	const route = await response.json();

	// --- Lines ---
	// The slow pair follows the main line to the junction north of Kettering,
	// then the branch. Up to there all four tracks run side by side.
	const mainTotal = along(route.main);
	const junction = distanceTo(route.main, mainTotal, route.branch[0]);
	const viaBranch = [...route.main.filter((_, i) => mainTotal[i] < junction), ...route.branch];
	const lines = {
		main: { points: route.main, total: mainTotal },
		branch: { points: viaBranch, total: along(viaBranch) },
	};

	// --- Map ---
	const map = L.map(node, { minZoom: 9, maxZoom: 16, zoomSnap: 0.25 });
	map.attributionControl.setPrefix('<a href="https://leafletjs.com">Leaflet</a>');
	const dark = window.matchMedia('(prefers-color-scheme: dark)');
	const background = L.tileLayer(TILES, { theme: () => (dark.matches ? 'Dark' : 'Light'), maxNativeZoom: 16, attribution: TILE_CREDIT }).addTo(map);
	dark.addEventListener('change', () => background.redraw());
	const home = L.latLngBounds([...route.main, ...route.branch]);
	// Room at the edges for the trains at each end, which stand beside the line.
	const showAll = () => map.fitBounds(home, { paddingTopLeft: [56, 32], paddingBottomRight: [56, 56] });
	showAll();

	// The lines: a pale bed under a dark rail, so they stand clear of the map.
	for (const points of [route.main, route.branch]) {
		L.polyline(points, { className: 'map-bed', weight: 9, interactive: false }).addTo(map);
	}
	for (const points of [route.main, route.branch]) {
		L.polyline(points, { className: 'map-rail', weight: 4, interactive: false }).addTo(map);
	}

	// Drawn over the rail and under the station dots: the picked train's trail.
	const trail = L.polyline([], { className: 'map-trail', weight: 5, interactive: false }).addTo(map);

	// Place names stand beside the line, under the trains. placeNames() below
	// moves one that a train is in the way of.
	const onMain = (name) => name in ROUTES[0].tracks[0].places;
	map.createPane('places').style.zIndex = 450;
	const names = Object.entries(route.places).map(([name, at]) => {
		const label = el('span', NO_STATION.has(name) ? 'map-place map-place-plain' : 'map-place totem', name);
		L.marker(at, {
			pane: 'places',
			interactive: false,
			keyboard: false,
			icon: L.divIcon({ className: 'map-place-icon', html: label, iconSize: [0, 0] }),
		}).addTo(map);
		L.circleMarker(at, { pane: 'places', className: 'map-stop', radius: 5, weight: 2, interactive: false }).addTo(map);
		return { at, label, spot: null };
	});

	// --- Segments: where each one is shown ---
	const segments = {}; // SEGxx -> { at, bearing, slot, follows, distance }
	for (const { follows, tracks } of ROUTES) {
		const line = lines[follows];
		const known = {};
		for (const [name, at] of Object.entries(route.places)) known[name] = distanceTo(line.points, line.total, at);

		tracks.forEach((track, n) => {
			const { placeAt } = locateSegments(layout[track.line] || [], track.places);
			const distances = spreadSegments(placeAt, known, line.total[line.total.length - 1]);
			(idsByLine[track.line] || []).forEach((id, i) => {
				const spot = spotAt(line.points, line.total, distances[i]);
				// Left to right facing north: Down Fast, Up Fast, Down Slow, Up Slow
				// where the four run together, otherwise just the pair.
				const together = distances[i] < junction;
				const slot = together ? (follows === 'main' ? n - 2 : n + 1) : n ? 1 : -1;
				segments[id] = { ...spot, slot, follows, distance: distances[i] };
			});
		});
	}

	// --- Trains ---
	// Each train is a dot on the line tied to a block beside it. The dots and
	// ties go in a layer under every block, so a tie never crosses a block.
	map.createPane('ties').style.zIndex = 590;
	const markers = new Map(); // key -> { marker, tie, lead, block, id }

	// Where the picked train has been: the line behind it, from the edge of
	// the map or from where it set out, if that is on the map. A train heading
	// north came up from the southern end. One heading south came down the
	// main line or the branch. Past the junction that is the line it is on.
	// South of it the timetable says: only a train from Corby calls there.
	// Without a timetable it is taken to have kept to its pair of tracks.
	const renderTrail = (train) => {
		if (!train) {
			trail.setLatLngs([]);
			return;
		}
		const stops = train.info?.stops || [];
		const calls = (name) => stops.some((stop) => stop.name === name);
		const fromBranch = Object.keys(route.places).some((name) => !onMain(name) && calls(name));
		const came = train.north || train.distance >= junction || !stops.length ? train.follows : fromBranch ? 'branch' : 'main';
		const line = lines[came];

		let from = train.north ? 0 : line.total[line.total.length - 1];
		const origin = route.places[stops[0]?.name];
		if (origin) {
			const setOut = distanceTo(line.points, line.total, origin);
			if (train.north ? setOut <= train.distance : setOut >= train.distance) from = setOut;
		}
		trail.setLatLngs(stretch(line.points, line.total, from, train.distance));
		trail.getElement()?.setAttribute('data-kind', train.kind);
	};

	// --- Keeping the place names clear of the trains ---
	const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
	const SIDES = [[-1, 0], [1, 0], [0, -1], [0, 1], [-1, -1], [1, -1], [-1, 1], [1, 1]];
	const DISTANCES = [12, 36, 64, 100]; // the last is clear of two trains side by side

	// Each name takes the spot nearest its place that covers no train, no other
	// name and as little of the line as possible, inside the edges of the map,
	// and stays put while it can.
	const placeNames = (trains) => {
		const blocks = trains.map((train) => {
			const { x, y } = map.latLngToLayerPoint(train.at);
			const [dx, dy] = standOff(train.bearing, train.slot, train.point);
			const [w, h] = [MARKER.width + 2 * MARKER.point, MARKER.height + 2 * MARKER.point];
			return { x: x + dx - w / 2, y: y + dy - h / 2, w, h };
		});
		const rail = [route.main, route.branch].flatMap((points) => {
			const spots = points.map((point) => map.latLngToLayerPoint(point));
			return spots.slice(1).flatMap((b, i) => {
				const a = spots[i];
				const steps = Math.min(200, Math.ceil(Math.hypot(b.x - a.x, b.y - a.y) / 6)) || 1;
				return Array.from({ length: steps }, (_, n) => ({ x: a.x + ((b.x - a.x) * n) / steps, y: a.y + ((b.y - a.y) * n) / steps, w: 0, h: 0 }));
			});
		});
		const corner = map.containerPointToLayerPoint([0, 0]);
		const size = map.getSize();
		const cutOff = (box) => box.x < corner.x || box.y < corner.y || box.x + box.w > corner.x + size.x || box.y + box.h > corner.y + size.y;
		const taken = [];
		for (const name of names) {
			const { x, y } = map.latLngToLayerPoint(name.at);
			const [w, h] = [name.label.offsetWidth, name.label.offsetHeight];
			let best = null;
			DISTANCES.forEach((distance, far) => {
				SIDES.forEach(([sx, sy], side) => {
					const [dx, dy] = [sx * (distance + w / 2), sy * (distance + h / 2)];
					const box = { x: x + dx - w / 2, y: y + dy - h / 2, w, h };
					const id = `${far} ${side}`;
					const cost =
						(cutOff(box) ? 50 : 0) +
						100 * [...blocks, ...taken].filter((other) => overlap(box, other)).length +
						4 * rail.filter((spot) => overlap(box, spot)).length +
						3 * far + side / 10 - (id === name.spot ? 2 : 0);
					if (!best || cost < best.cost) best = { cost, id, box, dx, dy };
				});
			});
			taken.push(best.box);
			name.spot = best.id;
			name.label.style.translate = `calc(-50% + ${best.dx.toFixed(1)}px) calc(-50% + ${best.dy.toFixed(1)}px)`;
		}
	};

	let shown = []; // the trains as last drawn
	map.on('zoomend', () => placeNames(shown));

	// Each train is { key, id, headcode, kind, direction, location, info }.
	const render = (present, picked) => {
		const wanted = new Map();
		for (const train of present) {
			const segment = segments[train.id];
			const north = train.direction === 'down';
			wanted.set(train.key, { ...train, ...segment, north, point: pointing(segment.bearing + (north ? 0 : 180)) });
		}
		shown = [...wanted.values()];

		for (const [key, held] of markers) {
			if (!wanted.has(key)) {
				held.marker.remove();
				held.tie.remove();
				markers.delete(key);
			}
		}

		for (const [key, train] of wanted) {
			let held = markers.get(key);
			if (!held) {
				const lead = el('span', 'map-train-lead');
				const spot = el('span', 'map-train-mark');
				spot.append(lead, el('span', 'map-train-spot'));
				const tie = L.marker(train.at, {
					pane: 'ties',
					interactive: false,
					keyboard: false,
					icon: L.divIcon({ className: 'map-train-icon', html: spot, iconSize: [0, 0] }),
				}).addTo(map);
				const block = el('span', 'map-train map-train-mark', train.headcode);
				const marker = L.marker(train.at, {
					icon: L.divIcon({ className: 'map-train-icon', html: block, iconSize: [0, 0] }),
					riseOnHover: true,
				}).addTo(map);
				marker.on('click', () => onPick(key));
				held = { marker, tie, lead, block };
				markers.set(key, held);
			} else if (held.id !== train.id) {
				const icons = [held.marker.getElement(), held.tie.getElement()];
				for (const icon of icons) icon?.classList.add('moving');
				clearTimeout(held.settle);
				held.settle = setTimeout(() => icons.forEach((icon) => icon?.classList.remove('moving')), MOVE_MS + 100);
				held.marker.setLatLng(train.at);
				held.tie.setLatLng(train.at);
			}
			held.id = train.id;

			const [dx, dy] = standOff(train.bearing, train.slot, train.point);
			held.block.style.translate = `calc(-50% + ${dx.toFixed(1)}px) calc(-50% + ${dy.toFixed(1)}px)`;
			held.block.dataset.point = train.point;
			held.lead.style.width = `${Math.hypot(dx, dy).toFixed(1)}px`;
			held.lead.style.rotate = `${Math.atan2(dy, dx).toFixed(3)}rad`;
			held.block.dataset.kind = train.kind;
			held.lead.parentElement.dataset.kind = train.kind;
			const summary = [train.headcode, service(train) || train.type, train.location, running(train)].filter(Boolean).join(', ');
			const icon = held.marker.getElement();
			if (icon) {
				icon.title = summary;
				icon.setAttribute('aria-label', summary);
				icon.classList.toggle('picked', key === picked);
			}
		}

		renderTrail(wanted.get(picked));
		placeNames(shown);
	};

	return { render, showAll, resize: () => map.invalidateSize() };
};
