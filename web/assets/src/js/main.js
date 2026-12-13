// The track diagram and the Desborough departure board. What the lines are,
// the live connection and the train list are in lib/tracker.js, shared with
// the map (map.js).
import { ROUTES, HOME, NO_STATION, trainClass, el, locateSegments, service, loadLayout, headcodeIn, renderTrainList, connect } from './lib/tracker.js';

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
};

document.addEventListener('DOMContentLoaded', async () => {
	const loaded = await loadLayout();
	if (!loaded) return;
	const { layout, idsByLine } = loaded;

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

		renderTrainList(present);
	};

	// --- Live data ---
	let seen = false; // a segments message has arrived, so the board can be drawn
	const live = connect({
		onSegments: (data) => {
			for (const [id, value] of Object.entries(data)) {
				const segment = segments[id];
				if (!segment) continue;

				const headcode = headcodeIn(value);
				if (headcode) {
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
			seen = true;
			renderTrains();
		},
		onInfo: (data) => {
			trainInfo = data;
			if (seen) renderTrains();
		},
	});
	if (!live) return;

	// Keeps the board clock moving.
	const tick = () => {
		boardClock.textContent = new Date().toLocaleTimeString('en-GB');
	};
	tick();
	setInterval(tick, 1000);
});
