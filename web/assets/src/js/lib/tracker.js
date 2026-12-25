// Shared by every page: which lines there are, what a headcode means, where
// each segment is, the live connection and the status in the header.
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

// Every place on the map, south to north, as PLACE_ORDER in passing_log.py.
export const PLACE_ORDER = ['Wellingborough', 'Kettering', 'Desborough', 'Market Harborough', 'Corby'];

// Named places trains pass without a station to stop at (Desborough's closed
// in 1968). Drawn with a broken platform, so they don't read as
// somewhere a train calls.
export const NO_STATION = new Set(['Desborough']);

// The backend publishes every 5 seconds; well past that, something has stopped.
const STALE_AFTER_MS = 30_000;

// The first digit of a headcode is the class of train. `kind` picks the
// marker colour (--kind-* in main.css); `short` is its name in the train list.
const TRAIN_CLASSES = {
	0: { type: 'Light locomotive', short: 'Light engine', kind: 'other' },
	1: { type: 'Express passenger', short: 'Express', kind: 'express' },
	2: { type: 'Stopping passenger', short: 'Stopping train', kind: 'stopping' },
	3: { type: 'Parcels or priority empty stock', short: 'Parcels or empty train', kind: 'empty' },
	4: { type: 'Freight, up to 75 mph', short: 'Freight', kind: 'freight' },
	5: { type: 'Empty coaching stock', short: 'Empty train', kind: 'empty' },
	6: { type: 'Freight, up to 60 mph', short: 'Freight', kind: 'freight' },
	7: { type: 'Freight, up to 45 mph', short: 'Freight', kind: 'freight' },
	8: { type: 'Freight, up to 35 mph', short: 'Freight', kind: 'freight' },
	9: { type: 'Special working', short: 'Special', kind: 'other' },
};

export const trainClass = (headcode) =>
	/^\d[A-Z]\d\d$/.test(headcode)
		? TRAIN_CLASSES[headcode[0]]
		: { type: 'Not a standard headcode', short: 'Train', kind: 'other' };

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
export const lateness = (late) =>
	typeof late !== 'number' ? '' : late > 0 ? `${late} min late` : late < 0 ? `${-late} min early` : 'On time';
export const running = (train) => lateness(train.info?.late);

export const plural = (n, word) => `${n.toLocaleString('en-GB')} ${word}${n === 1 ? '' : 's'}`;

// "down" (north) or "up" (south).
export const heading = (direction) => (direction === 'down' ? 'North' : 'South');

const minutesOf = (time) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));

// Minutes from now until a clock time (HH:MM), negative once it has gone.
export const minutesUntil = (time) => {
	const now = new Date();
	const ahead = (minutesOf(time) - now.getHours() * 60 - now.getMinutes() + 1440) % 1440;
	return ahead > 720 ? ahead - 1440 : ahead; // either side of midnight
};

// Which way a train is going by its timetable, from its times at our places
// (`at` in trains/info), or null. As booked_direction in passing_log.py.
export const bookedDirection = (at) => {
	const places = PLACE_ORDER.filter((place) => at?.[place]);
	if (places.length < 2) return null;
	const [south, north] = [places[0], places[places.length - 1]].map((place) => minutesOf(at[place]));
	return (north - south + 1440) % 1440 < 720 ? 'down' : 'up';
};

// The header's status: a word or two, then the rest of the sentence, which a
// phone has no room for. When something is wrong the phone gets it as a line
// of its own (#status_notice).
export const setStatus = (state, text, more = '') => {
	document.body.dataset.state = state;
	document.getElementById('status_text').textContent = text;
	const rest = document.getElementById('status_more');
	rest.textContent = more;
	// The time of each update isn't worth reading out every 5 seconds.
	rest.setAttribute('aria-hidden', String(state === 'live'));
	const notice = document.getElementById('status_notice');
	if (notice) {
		notice.hidden = !['offline', 'stale', 'error'].includes(state);
		notice.textContent = text + more;
	}
};

// The layout, with SEG00, SEG01, ... numbered in file order across all lines,
// as the backend does. Sets the status and returns null if it can't be loaded.
export const loadLayout = async () => {
	let layout;
	try {
		layout = await fetch('segments.json', { cache: 'no-cache' }).then((r) => r.json());
	} catch (err) {
		console.error('Could not load segments.json', err);
		setStatus('error', 'Problem', ': couldn’t load the track layout. Reload to try again.');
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

// Every segment by id, with which line it is on, what it is near, and how many
// segments are still to go before a train on it reaches HOME: 0 there,
// negative once past, null if the line never gets there.
export const describeSegments = ({ layout, idsByLine }) => {
	const segments = {};
	for (const { follows, tracks } of ROUTES) {
		for (const track of tracks) {
			const { placeAt, locations } = locateSegments(layout[track.line] || [], track.places);
			const homeIndex = placeAt.indexOf(HOME);
			const down = track.towards === 'far';
			// Past Kettering the slow pair only goes to Corby.
			const kettering = placeAt.indexOf('Kettering');
			(idsByLine[track.line] || []).forEach((id, index) => {
				segments[id] = {
					id,
					index,
					follows,
					lineId: track.line,
					line: track.name,
					direction: down ? 'down' : 'up',
					location: locations[index],
					atPlace: Boolean(placeAt[index]),
					onBranch: follows === 'branch' && index > kettering,
					toHome: homeIndex < 0 ? null : down ? homeIndex - index : index - homeIndex,
				};
			});
		}
	}
	return segments;
};

// --- Live connection ---
// Connects to the broker and keeps the status in the header current.
// `onSegments` gets each trains/segments message ({ SEGxx: { trains: [...] } }),
// `onInfo` each trains/info one and `onNext` each trains/next one. A page that
// only shows the status needs none of them. Returns false if no broker is configured.
export const connect = ({ onSegments, onInfo, onNext } = {}) => {
	let connected = false;
	let everConnected = false;
	let lastDataAt = 0;

	const renderStatus = () => {
		if (!connected) {
			if (everConnected) setStatus('offline', 'Offline', ': connection lost, trying again.');
			else setStatus('connecting', 'Connecting');
			return;
		}
		if (!lastDataAt) {
			setStatus('waiting', 'Connected', ', waiting for the first update');
			return;
		}
		const sinceData = Date.now() - lastDataAt;
		if (sinceData > STALE_AFTER_MS) {
			const age = sinceData < 90_000 ? 'over 30 seconds' : plural(Math.round(sinceData / 60_000), 'minute');
			setStatus('stale', 'No updates', ` for ${age}. The tracker may have stopped.`);
		} else {
			setStatus('live', 'Live', `, updated ${new Date(lastDataAt).toLocaleTimeString('en-GB')}`);
		}
	};

	const cfg = window.MQTT_CONFIG || {};
	if (!cfg.host || !cfg.port) {
		console.error('MQTT_CONFIG missing host/port');
		setStatus('error', 'Not set up', ': no MQTT broker is configured. Set MQTT_HOST in .env and restart the web server.');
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
		if (onInfo) client.subscribe('trains/info', { qos: 0 });
		// Retained: the next train booked past HOME.
		if (onNext) client.subscribe('trains/next', { qos: 0 });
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
			onInfo?.(data);
			return;
		}
		if (topic === 'trains/next') {
			onNext?.(data);
			return;
		}

		lastDataAt = Date.now();
		onSegments?.(data);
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
