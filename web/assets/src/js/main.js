// Segment layout comes from web/segments.json, the same file the backend reads,
// so the diagram and the backend's SEGxx ids can't drift apart.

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
const ROUTES = [
	{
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
const HOME = 'Desborough';

// Named places trains pass without a station to stop at (Desborough's closed
// in 1968). Drawn with a broken platform, so they don't read as
// somewhere a train calls.
const NO_STATION = new Set(['Desborough']);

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

const trainClass = (headcode) =>
	/^\d[A-Z]\d\d$/.test(headcode)
		? TRAIN_CLASSES[headcode[0]]
		: { type: 'Not a standard headcode', kind: 'other' };

// Tailwind classes for the pieces built here. The track geometry itself
// (stretch, seg, place, train, entry) is in main.css.
const CLS = {
	route: 'flex justify-center gap-3 wide:flex-col wide:justify-normal',
	places: 'places flex flex-[0_1_9rem] flex-col-reverse gap-(--seg-gap) wide:flex-none wide:flex-row',
	// Where a place name sits on the strip: beside its segment north-up, centred
	// over it left-to-right. Stations get a totem sign; other places plain text.
	placeAt: 'absolute top-1/2 right-0 -translate-y-1/2 whitespace-nowrap wide:right-auto wide:left-1/2 wide:-translate-x-1/2',
	placePlain: 'text-[0.9375rem] leading-5 font-bold',
	// The line's name at the southern end of its track, and the matching gap
	// on the place-name strip.
	trackName:
		'h-6 flex-none text-center text-xs leading-6 whitespace-nowrap text-muted ' +
		'wide:h-auto wide:w-18 wide:text-left wide:leading-none',
	trackNameGap: 'h-6 flex-none wide:h-auto wide:w-18',
	tracks: 'flex gap-3 wide:flex-col wide:gap-2.5',
	track: 'flex w-18 flex-none flex-col-reverse items-stretch gap-(--seg-gap) wide:w-auto wide:flex-row wide:items-center',
	// Both ends of a track get a cap so the pair stays the same length; the
	// end a train enters from also gets the arrow.
	cap: 'size-3 flex-none self-center',
	blank: 'min-h-0 min-w-0 flex-1',
	train: 'train text-[0.8125rem] font-bold tracking-[0.03em] whitespace-nowrap text-white tabular-nums',
	// Departure board row: position, headcode, description, status. On narrow
	// screens the description drops to a second line under the headcode.
	boardRow: 'grid grid-cols-[3ch_auto_1fr] items-baseline gap-x-[1.25ch] wide:grid-cols-[3ch_auto_1fr_auto]',
	boardDesc: 'order-last col-span-full pl-[4.25ch] wide:order-none wide:col-span-1 wide:pl-0',
	boardStatus: 'text-right whitespace-nowrap',
	boardEmpty: 'col-span-2 wide:col-span-3',
	cell: 'border-t border-rule py-1.5 pr-5 last:pr-0 wide:pr-10',
	headcode: 'font-bold tracking-[0.03em] tabular-nums',
	swatch: 'mr-2 inline-block size-3 bg-kind',
};

const el = (tag, className, text) => {
	const node = document.createElement(tag);
	if (className) node.className = className;
	if (text !== undefined) node.textContent = text;
	return node;
};

// One location name per segment: the place itself, or where it lies
// relative to the nearest named places.
const locateSegments = (segmentBerths, places) => {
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

document.addEventListener('DOMContentLoaded', async () => {
	const statusText = document.getElementById('status_text');
	const setStatus = (state, text) => {
		document.body.dataset.state = state;
		statusText.textContent = text;
	};

	let layout;
	try {
		layout = await fetch('segments.json', { cache: 'no-cache' }).then((r) => r.json());
	} catch (err) {
		console.error('Could not load segments.json', err);
		setStatus('error', 'Couldn’t load the track layout. Reload to try again.');
		return;
	}

	// SEG00, SEG01, ... numbered in file order across all lines, as the backend does.
	const idsByLine = {};
	let segIndex = 0;
	for (const [line, lineSegments] of Object.entries(layout)) {
		idsByLine[line] = lineSegments.map(() => `SEG${String(segIndex++).padStart(2, '0')}`);
	}

	// --- Diagram ---
	const segments = {}; // SEGxx -> { node, label, line, location, toHome }
	const order = []; // SEGxx ids in the order the train list shows them
	const diagram = document.getElementById('diagram');

	// The two tracks of a pair are divided into different numbers of segments
	// between the same two places. To keep each place lined up across the pair,
	// a track is drawn as stretches (before a place, the place, between places,
	// ...) and each stretch takes the width of the longer track's stretch.
	const toStretches = (placeAt) => {
		const stretches = [[]];
		placeAt.forEach((name, i) => {
			if (name) stretches.push([i], []);
			else stretches[stretches.length - 1].push(i);
		});
		return stretches;
	};

	const stretchNode = (share) => {
		const node = el('div', 'stretch');
		node.style.setProperty('--share', share);
		return node;
	};

	for (const route of ROUTES) {
		const routeNode = el('section', CLS.route);
		const tracks = el('div', CLS.tracks);

		const located = route.tracks.map((track) => ({
			track,
			ids: idsByLine[track.line] || [],
			...locateSegments(layout[track.line] || [], track.places),
		}));
		for (const t of located) t.stretches = toStretches(t.placeAt);
		const shares = located[0].stretches.map((_, n) =>
			Math.max(1, ...located.map((t) => (t.stretches[n] || []).length)),
		);

		// Place names run along the top of the pair.
		const names = el('div', CLS.places);
		names.append(el('span', CLS.trackNameGap), el('span', CLS.cap));
		located[0].stretches.forEach((indexes, n) => {
			const node = stretchNode(shares[n]);
			const name = located[0].placeAt[indexes[0]];
			if (name) {
				node.append(el('span', `${CLS.placeAt} ${NO_STATION.has(name) ? CLS.placePlain : 'totem'}`, name));
			}
			names.append(node);
		});
		names.append(el('span', CLS.cap));
		routeNode.append(names);

		for (const { track, ids, placeAt, locations, stretches } of located) {
			const trackNode = el('div', CLS.track);
			trackNode.dataset.towards = track.towards;
			trackNode.append(el('span', CLS.trackName, track.name));
			trackNode.append(el('span', track.towards === 'far' ? `${CLS.cap} entry` : CLS.cap));

			stretches.forEach((indexes, n) => {
				const node = stretchNode(shares[n] ?? indexes.length);
				// A shorter track just stops short at either end of the diagram.
				const blanks = Array.from({ length: (shares[n] ?? 0) - indexes.length }, () => el('div', CLS.blank));
				const isEnd = n === 0 || n === stretches.length - 1;
				if (isEnd && n === 0) node.append(...blanks);

				for (const i of indexes) {
					const id = ids[i];
					const segNode = el('div', !placeAt[i] ? 'seg' : NO_STATION.has(placeAt[i]) ? 'seg place no-station' : 'seg place');
					const label = el('span', CLS.train);
					segNode.append(label);
					node.append(segNode);
					// Segments still to go before this track reaches HOME: positive on
					// the approach, 0 there, negative once past. null if it never does.
					const homeIndex = placeAt.indexOf(HOME);
					const toHome = homeIndex < 0 ? null : track.towards === 'far' ? homeIndex - i : i - homeIndex;
					segments[id] = { node: segNode, label, line: track.name, location: locations[i], toHome };
					order.push(id);
				}

				if (isEnd && n !== 0) node.append(...blanks);
				trackNode.append(node);
			});

			trackNode.append(el('span', track.towards === 'near' ? `${CLS.cap} entry` : CLS.cap));
			tracks.append(trackNode);
		}

		routeNode.append(tracks);
		diagram.append(routeNode);
	}

	// --- Passing Desborough + train list ---
	const occupied = new Map(); // SEGxx -> headcode
	let trainInfo = {}; // headcode -> { from, to, operator, due, expected, late }
	const homeSection = document.getElementById('desborough');
	const boardRows = document.getElementById('board_rows');
	const boardClock = document.getElementById('board_clock');

	// Where the train is from and going, when the backend knows (trains/info).
	const service = (train) => (train.info?.to ? `${train.info.from} to ${train.info.to}` : '');

	// "3 min late", "2 min early", "On time", or '' when no report has come in.
	const running = (train) => {
		const late = train.info?.late;
		if (typeof late !== 'number') return '';
		return late > 0 ? `${late} min late` : late < 0 ? `${-late} min early` : 'On time';
	};

	// The right-hand column for a train still on its way: its time past
	// Desborough when known, as a departure board would give it, otherwise
	// how many segments away it is.
	const boardWhen = (train) => {
		const { due, expected, late } = train.info || {};
		if (expected && late > 0) return `Exp ${expected}`;
		if (due) return `Due ${expected || due}`;
		return train.toHome === 1 ? '1 segment' : `${train.toHome} segments`;
	};

	// Corby trains share the fast lines south of Kettering, then turn off onto
	// the slow pair, so they never reach Desborough. The backend gives a train
	// a time past Desborough only if it is booked this way, so a train whose
	// schedule is known but has no such time is left off the approach.
	const comingThisWay = (train) => !train.info?.to || Boolean(train.info.due);

	const boardRow = (position, train, status, statusClass = '') => {
		const row = el('li', CLS.boardRow);
		row.append(
			el('span', '', position),
			el('span', '', train.headcode),
			el('span', CLS.boardDesc, service(train) || `${train.type}, ${train.line}`),
			el('span', `${CLS.boardStatus} ${statusClass}`, status),
		);
		return row;
	};

	const boardEmptyRow = (position, message) => {
		const row = el('li', CLS.boardRow);
		row.append(el('span', '', position), el('span', CLS.boardEmpty, message));
		return row;
	};

	const ORDINALS = ['1st', '2nd'];

	const trainsSection = document.getElementById('trains');
	const trainCount = document.getElementById('train_count');
	const trainTable = document.getElementById('train_table');
	const trainRows = document.getElementById('train_rows');

	const renderTrains = () => {
		const present = order
			.filter((id) => occupied.has(id))
			.map((id) => {
				const headcode = occupied.get(id);
				return { headcode, info: trainInfo[headcode], ...trainClass(headcode), ...segments[id] };
			});

		// Board: trains passing now, then the closest ones still on their way,
		// from either direction. Closeness is counted in segments, which are not
		// all the same length on the ground.
		const passing = present.filter((train) => train.toHome === 0);
		const approaching = present
			.filter((train) => train.toHome > 0 && comingThisWay(train))
			.sort((a, b) => a.toHome - b.toHome)
			.slice(0, ORDINALS.length);

		boardRows.replaceChildren(
			...(passing.length
				? passing.map((train) => boardRow('Now', train, 'Passing', 'text-led-green'))
				: [boardEmptyRow('Now', 'No train passing')]),
			...(approaching.length
				? approaching.map((train, n) =>
						boardRow(ORDINALS[n], train, boardWhen(train)),
					)
				: [boardEmptyRow(ORDINALS[0], 'No train approaching')]),
		);
		homeSection.hidden = false;

		const rows = present.map((train) => {
			const row = el('tr');
			const code = el('td', `${CLS.cell} ${CLS.headcode}`);
			const swatch = el('span', CLS.swatch);
			swatch.dataset.kind = train.kind;
			code.append(swatch, train.headcode);
			row.append(
				code,
				el('td', CLS.cell, train.type),
				el('td', CLS.cell, service(train)),
				el('td', CLS.cell, train.location),
				el('td', CLS.cell, train.line),
				el('td', CLS.cell, running(train)),
			);
			return row;
		});

		trainCount.textContent =
			rows.length === 0 ? 'No trains on these lines right now'
			: rows.length === 1 ? '1 train on these lines'
			: `${rows.length} trains on these lines`;
		trainRows.replaceChildren(...rows);
		trainTable.hidden = rows.length === 0;
		trainsSection.hidden = false;
	};

	// --- Status ---
	let connected = false;
	let everConnected = false;
	let lastDataAt = 0;

	const age = (ms) => {
		const seconds = Math.round(ms / 1000);
		return seconds < 90 ? `${seconds} seconds` : `${Math.round(seconds / 60)} minutes`;
	};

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

	// --- MQTT ---
	const cfg = window.MQTT_CONFIG || {};
	if (!cfg.host || !cfg.port) {
		console.error('MQTT_CONFIG missing host/port');
		setStatus('error', 'No MQTT broker is configured. Set MQTT_HOST in .env and restart the web server.');
		return;
	}

	const mqtt_url = `${cfg.secure ? 'wss' : 'ws'}://${cfg.host}:${cfg.port}`;
	const client = mqtt.connect(mqtt_url, {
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
			trainInfo = data;
			if (lastDataAt) renderTrains();
			return;
		}

		for (const [id, value] of Object.entries(data)) {
			const segment = segments[id];
			if (!segment) continue;

			const trains = Array.isArray(value?.trains) ? value.trains : [];
			if (trains.length > 0) {
				const headcode = String(trains[0]);
				occupied.set(id, headcode);
				segment.node.classList.add('occupied');
				segment.label.textContent = headcode;
				segment.label.dataset.kind = trainClass(headcode).kind;
			} else {
				occupied.delete(id);
				segment.node.classList.remove('occupied');
				segment.label.textContent = '';
			}
		}

		lastDataAt = Date.now();
		renderTrains();
		renderStatus();
	});

	// Keeps the "no update for..." age and the board clock moving.
	const tick = () => {
		renderStatus();
		boardClock.textContent = new Date().toLocaleTimeString('en-GB');
	};
	tick();
	setInterval(tick, 1000);

	// Clean up on page exit
	window.addEventListener('beforeunload', () => {
		try { client.end(true); } catch { }
	});
});
