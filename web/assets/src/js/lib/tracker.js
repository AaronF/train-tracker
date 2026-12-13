// Shared by the track diagram (main.js) and the map (map.js): which lines
// there are, what a headcode means, the live connection and the train list.
//
// Segment layout comes from web/segments.json, the same file the backend reads,
// so the pages and the backend's SEGxx ids can't drift apart.

// How the lines in segments.json are drawn. Each route is a pair of tracks.
// segments.json lists every line from its southern end, so "far" means
// northbound and "near" means southbound. Within a pair the northbound track
// comes first: trains keep left, so it sits on top when the diagram runs left
// to right, and on the left when it runs north-up.
//
// Lines carry their railway names: "Down" runs away from London, "Up" towards
// it. Lines 1 and 2 are the fast pair; 3 and 4 are the slow pair, which
// carries on to Corby.
//
// `places` names the segment that holds a given signal berth, so the names
// follow the berths if segments.json is regrouped. Stations are placed from
// the OpenTrainTimes signalling map and from where trains dwell. Desborough
// (closed, so not on that map) is placed from train timings: it sits about
// a quarter of a mile south of signals 195/198, inside berths 0195 and 0194.
//
// `follows` is the line in web/map_route.json the pair runs along on the map:
// the main line throughout, or the main line and then the branch to Corby.
export const ROUTES = [
	{
		follows: 'main',
		tracks: [
			{
				line: 'line_1',
				towards: 'far',
				name: 'Down Fast',
				places: { Wellingborough: '0027', Kettering: '0053', Desborough: '0195', 'Market Harborough': '0209' },
			},
			{
				line: 'line_2',
				towards: 'near',
				name: 'Up Fast',
				places: { Wellingborough: '0028', Kettering: '0054', Desborough: '0194', 'Market Harborough': '0214' },
			},
		],
	},
	{
		follows: 'branch',
		tracks: [
			{
				line: 'line_3',
				towards: 'far',
				name: 'Down Slow',
				places: { Wellingborough: '6063', Kettering: '0057', Corby: '3975' },
			},
			{
				line: 'line_4',
				towards: 'near',
				name: 'Up Slow',
				places: { Wellingborough: '6066', Kettering: '0059', Corby: '3962' },
			},
		],
	},
];

// The place the departure board watches.
export const HOME = 'Desborough';

// Named places trains pass without a station to stop at (Desborough's closed
// in 1968). Drawn with a broken platform, so they don't read as
// somewhere a train calls.
export const NO_STATION = new Set(['Desborough']);

// The backend publishes every 5 seconds; well past that, something has stopped.
const STALE_AFTER_MS = 30_000;

// The first digit of a headcode is the class of train. `kind` picks the
// marker colour (see the legend in index.html and --kind-* in main.css).
const TRAIN_CLASSES = {
	0: { type: 'Light locomotive', kind: 'other' },
	1: { type: 'Express passenger', kind: 'express' },
	2: { type: 'Stopping passenger', kind: 'stopping' },
	3: { type: 'Parcels or priority empty stock', kind: 'empty' },
	4: { type: 'Freight, up to 75 mph', kind: 'freight' },
	5: { type: 'Empty coaching stock', kind: 'empty' },
	6: { type: 'Freight, up to 60 mph', kind: 'freight' },
	7: { type: 'Freight, up to 45 mph', kind: 'freight' },
	8: { type: 'Freight, up to 35 mph', kind: 'freight' },
	9: { type: 'Special working', kind: 'other' },
};

export const trainClass = (headcode) =>
	/^\d[A-Z]\d\d$/.test(headcode)
		? TRAIN_CLASSES[headcode[0]]
		: { type: 'Not a standard headcode', kind: 'other' };

export const el = (tag, className, text) => {
	const node = document.createElement(tag);
	if (className) node.className = className;
	if (text !== undefined) node.textContent = text;
	return node;
};

// One location name per segment: the place itself, or where it lies
// relative to the nearest named places.
export const locateSegments = (segmentBerths, places) => {
	const placeAt = segmentBerths.map(
		(berths) => Object.keys(places).find((name) => berths.includes(places[name])) || null,
	);
	const locations = placeAt.map((name, i) => {
		if (name) return name;
		const before = placeAt.slice(0, i).filter(Boolean).pop();
		const after = placeAt.slice(i + 1).find(Boolean);
		if (before && after) return `Between ${before} and ${after}`;
		if (after) return `South of ${after}`;
		if (before) return `North of ${before}`;
		return '';
	});
	return { placeAt, locations };
};

// Where the train is from and going, when the backend knows (trains/info).
export const service = (train) => (train.info?.to ? `${train.info.from} to ${train.info.to}` : '');

// "3 min late", "2 min early", "On time", or '' when no report has come in.
export const running = (train) => {
	const late = train.info?.late;
	if (typeof late !== 'number') return '';
	return late > 0 ? `${late} min late` : late < 0 ? `${-late} min early` : 'On time';
};

export const setStatus = (state, text) => {
	document.body.dataset.state = state;
	document.getElementById('status_text').textContent = text;
};

// The layout, with SEG00, SEG01, ... numbered in file order across all lines,
// as the backend does. Sets the status and returns null if it can't be loaded.
export const loadLayout = async () => {
	let layout;
	try {
		layout = await fetch('segments.json', { cache: 'no-cache' }).then((r) => r.json());
	} catch (err) {
		console.error('Could not load segments.json', err);
		setStatus('error', 'Couldn’t load the track layout. Reload to try again.');
		return null;
	}

	const idsByLine = {};
	let segIndex = 0;
	for (const [line, lineSegments] of Object.entries(layout)) {
		idsByLine[line] = lineSegments.map(() => `SEG${String(segIndex++).padStart(2, '0')}`);
	}
	return { layout, idsByLine };
};

// The headcode in one segment of a trains/segments message, or null if empty.
export const headcodeIn = (value) => {
	const trains = Array.isArray(value?.trains) ? value.trains : [];
	return trains.length > 0 ? String(trains[0]) : null;
};

// --- Train list ---
const CELL = 'border-t border-rule py-1.5 pr-5 last:pr-0 wide:pr-10';

// Fills the table every page carries under its picture of the line. Each
// train is { headcode, type, kind, info, location, line }.
export const renderTrainList = (trains) => {
	const rows = trains.map((train) => {
		const row = el('tr');
		const code = el('td', `${CELL} font-bold tracking-[0.03em] tabular-nums`);
		const swatch = el('span', 'mr-2 inline-block size-3 bg-kind');
		swatch.dataset.kind = train.kind;
		code.append(swatch, train.headcode);
		row.append(
			code,
			el('td', CELL, train.type),
			el('td', CELL, service(train)),
			el('td', CELL, train.location),
			el('td', CELL, train.line),
			el('td', CELL, running(train)),
		);
		return row;
	});

	document.getElementById('train_count').textContent =
		rows.length === 0 ? 'No trains on these lines right now'
		: rows.length === 1 ? '1 train on these lines'
		: `${rows.length} trains on these lines`;
	document.getElementById('train_rows').replaceChildren(...rows);
	document.getElementById('train_table').hidden = rows.length === 0;
	document.getElementById('trains').hidden = false;
};

// --- Live connection ---
const age = (ms) => {
	const seconds = Math.round(ms / 1000);
	return seconds < 90 ? `${seconds} seconds` : `${Math.round(seconds / 60)} minutes`;
};

// Connects to the broker and keeps the status line current. `onSegments`
// gets each trains/segments message ({ SEGxx: { trains: [...] } }) and
// `onInfo` each trains/info one. Returns false if no broker is configured.
export const connect = ({ onSegments, onInfo }) => {
	let connected = false;
	let everConnected = false;
	let lastDataAt = 0;

	const renderStatus = () => {
		if (!connected) {
			if (everConnected) setStatus('offline', 'Connection lost. Reconnecting.');
			else setStatus('connecting', 'Connecting');
			return;
		}
		if (!lastDataAt) {
			setStatus('waiting', 'Connected. Waiting for the first update.');
			return;
		}
		const sinceData = Date.now() - lastDataAt;
		if (sinceData > STALE_AFTER_MS) {
			setStatus('stale', `No update for ${age(sinceData)}. The tracker may have stopped.`);
		} else {
			setStatus('live', `Live. Updated ${new Date(lastDataAt).toLocaleTimeString('en-GB')}`);
		}
	};

	const cfg = window.MQTT_CONFIG || {};
	if (!cfg.host || !cfg.port) {
		console.error('MQTT_CONFIG missing host/port');
		setStatus('error', 'No MQTT broker is configured. Set MQTT_HOST in .env and restart the web server.');
		return false;
	}

	const client = mqtt.connect(`${cfg.secure ? 'wss' : 'ws'}://${cfg.host}:${cfg.port}`, {
		keepalive: 60,
		username: cfg.username,
		password: cfg.password,
		reconnectPeriod: 2000,
	});

	client.on('connect', () => {
		connected = true;
		everConnected = true;
		// Backend publishes one retained topic per line: trains/segments/line_1 .. line_4
		client.subscribe('trains/segments/+', { qos: 0 });
		// Retained, keyed by headcode: origin, destination, booked time and lateness.
		client.subscribe('trains/info', { qos: 0 });
		renderStatus();
	});

	client.on('close', () => {
		connected = false;
		renderStatus();
	});

	client.on('error', (err) => console.error('MQTT error', err));

	client.on('message', (topic, message) => {
		let data;
		try {
			data = JSON.parse(message.toString());
		} catch {
			console.error('Invalid JSON:', message.toString());
			return;
		}

		if (!data || typeof data !== 'object') return;

		if (topic === 'trains/info') {
			onInfo(data);
			return;
		}

		lastDataAt = Date.now();
		onSegments(data);
		renderStatus();
	});

	// Keeps the "no update for..." age moving.
	renderStatus();
	setInterval(renderStatus, 1000);

	// Clean up on page exit
	window.addEventListener('beforeunload', () => {
		try { client.end(true); } catch { }
	});
	return true;
};
