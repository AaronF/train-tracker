// The same trains as the track diagram, drawn where they are on the ground.
//
// web/map_route.json holds where the lines run (see tools/make_map_route.py).
// A train is only known to the signal section it is in, so each segment gets
// one spot on the line: the named places sit where they really are, and the
// segments between two places are spaced evenly between them. Clicking a
// train shows where it calls beside the map, and lights the line it has come
// along in the train's colour.
import L from 'leaflet';
import { ROUTES, NO_STATION, trainClass, el, locateSegments, service, running, setStatus, loadLayout, headcodeIn, renderTrainList, connect } from './lib/tracker.js';

// Esri's grey canvas: land, water and the main roads, with the town names on
// a layer of their own. There is a light one and a dark one, to go with the page.
const TILES = 'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_{theme}_Gray_{part}/MapServer/tile/{z}/{y}/{x}';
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

document.addEventListener('DOMContentLoaded', async () => {
	const loaded = await loadLayout();
	if (!loaded) return;
	const { layout, idsByLine } = loaded;

	let route;
	try {
		route = await fetch('map_route.json', { cache: 'no-cache' }).then((r) => r.json());
	} catch (err) {
		console.error('Could not load map_route.json', err);
		setStatus('error', 'Couldn’t load the map of the line. Reload to try again.');
		return;
	}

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
	const map = L.map('map', { minZoom: 9, maxZoom: 16 });
	map.attributionControl.setPrefix('<a href="https://leafletjs.com">Leaflet</a>');
	const dark = window.matchMedia('(prefers-color-scheme: dark)');
	const background = ['Base', 'Reference'].map((part) =>
		L.tileLayer(TILES, { theme: () => (dark.matches ? 'Dark' : 'Light'), part, maxNativeZoom: 16, attribution: part === 'Base' ? TILE_CREDIT : '' }).addTo(map),
	);
	dark.addEventListener('change', () => background.forEach((layer) => layer.redraw()));
	const home = L.latLngBounds([...route.main, ...route.branch]);
	const showAll = () => map.fitBounds(home, { padding: [48, 48] });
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

	// Place names sit under the trains, pushed off the line the way it is
	// heading, which is the one side a train marker never stands.
	const onMain = (name) => name in ROUTES[0].tracks[0].places;
	map.createPane('places').style.zIndex = 450;
	for (const [name, at] of Object.entries(route.places)) {
		const line = onMain(name) ? lines.main : lines.branch;
		const { bearing } = spotAt(line.points, line.total, distanceTo(line.points, line.total, at));
		const [dx, dy] = [Math.sin(toRadians(bearing)), -Math.cos(toRadians(bearing))];
		const label = el('span', NO_STATION.has(name) ? 'map-place map-place-plain' : 'map-place totem', name);
		label.style.translate = `calc(${(dx - 1) * 50}% + ${dx * 12}px) calc(${(dy - 1) * 50}% + ${dy * 12}px)`;
		L.marker(at, {
			pane: 'places',
			interactive: false,
			keyboard: false,
			icon: L.divIcon({ className: 'map-place-icon', html: label, iconSize: [0, 0] }),
		}).addTo(map);
		L.circleMarker(at, { pane: 'places', className: 'map-stop', radius: 5, weight: 2, interactive: false }).addTo(map);
	}

	// --- Segments: where each one is shown ---
	const segments = {}; // SEGxx -> { at, bearing, slot, point, line, location, follows, north, distance }
	const order = []; // SEGxx ids in the order the train list shows them
	for (const { follows, tracks } of ROUTES) {
		const line = lines[follows];
		const known = {};
		for (const [name, at] of Object.entries(route.places)) known[name] = distanceTo(line.points, line.total, at);

		tracks.forEach((track, n) => {
			const { placeAt, locations } = locateSegments(layout[track.line] || [], track.places);
			const distances = spreadSegments(placeAt, known, line.total[line.total.length - 1]);
			(idsByLine[track.line] || []).forEach((id, i) => {
				const spot = spotAt(line.points, line.total, distances[i]);
				// Left to right facing north: Down Fast, Up Fast, Down Slow, Up Slow
				// where the four run together, otherwise just the pair.
				const together = distances[i] < junction;
				const slot = together ? (follows === 'main' ? n - 2 : n + 1) : n ? 1 : -1;
				const heading = spot.bearing + (track.towards === 'far' ? 0 : 180);
				segments[id] = {
					...spot,
					slot,
					point: pointing(heading),
					line: track.name,
					location: locations[i],
					follows,
					north: track.towards === 'far',
					distance: distances[i],
				};
				order.push(id);
			});
		});
	}

	// --- Trains ---
	// Each train is a dot on the line tied to a block beside it. The dots and
	// ties go in a layer under every block, so a tie never crosses a block.
	map.createPane('ties').style.zIndex = 590;
	const occupied = new Map(); // SEGxx -> headcode
	let trainInfo = {}; // headcode -> { from, to, operator, due, expected, late }
	const markers = new Map(); // key -> { marker, tie, lead, block, id }

	// --- The picked train: who it is, how it's running and where it calls ---
	const detail = document.getElementById('detail');
	let picked = null; // key in `markers` of the train shown beside the map

	const stopRow = (state, name, time = '') => {
		const row = el('li');
		row.dataset.state = state;
		row.append(el('span', '', name), el('span', 'tabular-nums whitespace-nowrap', time));
		return row;
	};

	// The stops in order, with the train itself where it has got to: on a
	// stop's own row while it is there, otherwise on a row of its own
	// between the last stop it passed and the next.
	const timeline = (train) => {
		const stops = train.info?.stops || [];
		const list = el('ol', 'stops');
		const rows = stops.map((stop, i) => {
			const time = stop.time && (i === 0 ? `dep ${stop.time}` : i === stops.length - 1 ? `arr ${stop.time}` : stop.time);
			return stopRow(stop.passed ? 'passed' : stop.here ? 'now' : 'next', stop.name, time);
		});
		if (!stops.some((stop) => stop.here)) {
			const next = stops.findIndex((stop) => !stop.passed);
			rows.splice(next < 0 ? rows.length : next, 0, stopRow('now', train.location));
		}
		list.append(...rows);
		return list;
	};

	const renderDetail = (train) => {
		detail.toggleAttribute('data-empty', !train);
		if (!train) {
			detail.replaceChildren(el('p', 'text-sm text-muted', 'Click a train to see where it calls and where it has been.'));
			return;
		}

		const head = el('div', 'flex items-start gap-3');
		const code = el('span', 'flex-none rounded-sm bg-kind px-1.5 py-0.5 text-[0.9375rem] font-bold tracking-[0.03em] text-white tabular-nums', train.headcode);
		const title = el('div', 'min-w-0 flex-1');
		title.append(
			el('h2', 'leading-[1.25] font-bold', service(train) || train.type),
			el('p', 'mt-0.5 text-sm text-muted', [train.info?.operator, service(train) && train.type].filter(Boolean).join(' · ')),
		);
		const close = el('button', '-mt-1 -mr-1 flex-none rounded-sm px-2 py-0.5 text-xl leading-none text-muted hover:text-ink', '×');
		close.type = 'button';
		close.setAttribute('aria-label', 'Close');
		close.addEventListener('click', () => pick(null));
		head.append(code, title, close);

		const box = el('div');
		box.dataset.kind = train.kind;
		box.append(head);
		if (running(train)) box.append(el('p', 'mt-3 text-lg leading-[1.25] font-bold', running(train)));
		box.append(el('p', `${running(train) ? 'mt-0.5' : 'mt-3'} text-sm text-muted`, `${train.location}, ${train.line}`));
		if (train.info?.stops?.length) {
			box.append(timeline(train), el('p', 'mt-3 text-xs text-muted', 'Times are from the timetable.'));
		} else {
			box.append(el('p', 'mt-4 text-sm text-muted', 'No timetable found for this train.'));
		}
		detail.replaceChildren(box);
	};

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

	let shown = new Map(); // key -> train, as last drawn
	const pick = (key) => {
		picked = key;
		for (const [k, held] of markers) held.marker.getElement()?.classList.toggle('picked', k === key);
		renderDetail(shown.get(key));
		renderTrail(shown.get(key));
	};
	// On a narrow screen the panel is under the map: bring it into view.
	const reveal = () => {
		if (detail.getBoundingClientRect().top > window.innerHeight - 80) {
			detail.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
		}
	};
	renderDetail(null);

	const renderTrains = () => {
		const present = order
			.filter((id) => occupied.has(id))
			.map((id) => {
				const headcode = occupied.get(id);
				return { id, headcode, info: trainInfo[headcode], ...trainClass(headcode), ...segments[id] };
			});

		// A marker belongs to a headcode, so it slides along as the train moves
		// from segment to segment. The same headcode in two places (it happens
		// briefly as a train crosses between lines) gets a marker for each.
		const counts = {};
		const wanted = new Map();
		for (const train of present) {
			counts[train.headcode] = (counts[train.headcode] || 0) + 1;
			wanted.set(`${train.headcode} ${counts[train.headcode]}`, train);
		}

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
				marker.on('click', () => {
					pick(key);
					reveal();
				});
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
			}
		}

		// The picked train's panel follows it; a train that has left the map closes it.
		shown = wanted;
		if (picked) pick(wanted.has(picked) ? picked : null);

		renderTrainList(present);
	};

	// --- Live data ---
	let seen = false;
	connect({
		onSegments: (data) => {
			for (const [id, value] of Object.entries(data)) {
				if (!segments[id]) continue;
				const headcode = headcodeIn(value);
				if (headcode) occupied.set(id, headcode);
				else occupied.delete(id);
			}
			seen = true;
			renderTrains();
		},
		onInfo: (data) => {
			trainInfo = data;
			if (seen) renderTrains();
		},
	});

	document.getElementById('show_all').addEventListener('click', showAll);
});
