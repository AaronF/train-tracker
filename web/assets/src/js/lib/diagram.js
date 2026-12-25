// The track diagram: four lines from Wellingborough, the fast pair carrying on
// to Market Harborough and the slow pair turning off to Corby, as a signal box
// would draw them. A picture of a fixed size in pixels, which a narrow screen
// scrolls sideways.
import { ROUTES, HOME, NO_STATION, el, locateSegments } from './tracker.js';

const WIDTH = 1168;
const HEIGHT = 284;
const [LEFT, RIGHT] = [100, 1160]; // where the rails start and stop
const FIRST = 120; // the middle of the southernmost segment
const BEYOND = 66; // from the last place to the northernmost segment

// The two ends of the line up to Kettering, Desborough and Market Harborough
// share one x on every line. Between two places the segments are spaced evenly.
const PLACE_X = { Wellingborough: 220, Kettering: 500, Desborough: 800, 'Market Harborough': 1060, Corby: 1060 };
const LINE_Y = { line_1: 64, line_2: 98, line_3: 142, line_4: 176 };
// The slow pair drops away to Corby between these.
const BEND = { from: 580, to: 680, drop: 72 };

const RAIL = 4;
const GAP = 3; // between two segments' rails
const TRAIN = { width: 60, height: 30 };
const PLATFORM = { width: 60, height: 5, off: 19 }; // off: from the rail to the platform's near edge

const box = (className, x, y, w, h) => {
	const node = el('span', className);
	Object.assign(node.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });
	return node;
};

// The middle of each segment.
const centres = (placeAt) => {
	const places = placeAt.map((name, i) => ({ i, x: PLACE_X[name] })).filter(({ x }) => x !== undefined);
	const [first, last] = [places[0], places[places.length - 1]];
	return placeAt.map((_, i) => {
		if (i <= first.i) return first.i ? FIRST + ((first.x - FIRST) * i) / first.i : first.x;
		if (i >= last.i) return last.x + (i > last.i ? (BEYOND * (i - last.i)) / (placeAt.length - 1 - last.i) : 0);
		const after = places.find((place) => place.i >= i);
		const before = places[places.indexOf(after) - 1];
		return before.x + ((after.x - before.x) * (i - before.i)) / (after.i - before.i);
	});
};

// How far down a bending line has dropped by x.
const dropAt = (x) => BEND.drop * Math.max(0, Math.min(1, (x - BEND.from) / (BEND.to - BEND.from)));

// Draws the diagram in `node`, which scrolls. Returns { render(trains, picked), home() }.
// Trains are buttons with data-pick set to the train's key.
export const createDiagram = (node, { layout, idsByLine }) => {
	const canvas = el('div', 'diagram');
	Object.assign(canvas.style, { width: `${WIDTH}px`, height: `${HEIGHT}px` });
	const spots = {}; // SEGxx -> { x, y, w }: the middle of the segment and the room it has

	for (const { follows, tracks } of ROUTES) {
		const bends = follows === 'branch';
		tracks.forEach((track, n) => {
			const { placeAt } = locateSegments(layout[track.line] || [], track.places);
			const y = LINE_Y[track.line];
			const xs = centres(placeAt);
			const edges = [LEFT, ...xs.slice(1).map((x, i) => (xs[i] + x) / 2), RIGHT];

			const rail = (from, to, top) => {
				if (to - from > GAP) canvas.append(box('diagram-rail', from + GAP / 2, top - RAIL / 2, to - from - GAP, RAIL));
			};
			placeAt.forEach((name, i) => {
				const [from, to] = [edges[i], edges[i + 1]];
				if (!bends) rail(from, to, y);
				else {
					if (from < BEND.from) rail(from, Math.min(to, BEND.from + GAP / 2), y);
					if (to > BEND.to) rail(Math.max(from, BEND.to - GAP / 2), to, y + BEND.drop);
				}
				const at = { x: xs[i], y: y + (bends ? dropAt(xs[i]) : 0) };
				const room = Math.min(...[xs[i - 1], xs[i + 1]].filter((x) => x !== undefined).map((x) => Math.abs(x - xs[i])));
				spots[idsByLine[track.line][i]] = { ...at, w: Math.min(TRAIN.width, room - 2) };

				// A platform on the outer side of the pair. The two pairs are close
				// together up to Kettering, so there one serves both.
				const inner = PLACE_X[name] < BEND.from && (bends ? n === 0 : n === 1);
				if (name && !inner) {
					const top = n === 0 ? at.y - PLATFORM.off - PLATFORM.height : at.y + PLATFORM.off;
					canvas.append(box(`diagram-platform${NO_STATION.has(name) ? ' no-station' : ''}`, at.x - PLATFORM.width / 2, top, PLATFORM.width, PLATFORM.height));
				}
			});
			if (bends) {
				const slope = box('diagram-rail', BEND.from, y - RAIL / 2, Math.hypot(BEND.to - BEND.from, BEND.drop), RAIL);
				slope.style.transformOrigin = '0 50%';
				slope.style.rotate = `${Math.atan2(BEND.drop, BEND.to - BEND.from)}rad`;
				canvas.append(slope);
			}
			const label = el('span', 'diagram-note', track.name);
			Object.assign(label.style, { left: '0', top: `${y - 9}px` });
			canvas.append(label);
		});
	}

	for (const [name, x] of Object.entries(PLACE_X)) {
		const label = el('span', NO_STATION.has(name) ? 'diagram-place plain' : 'diagram-place totem', name);
		Object.assign(label.style, { left: `${x}px`, top: `${name === 'Corby' ? 164 : 14}px` });
		canvas.append(label);
	}
	for (const [text, style] of [['← London', { left: `${LEFT}px`, top: '206px' }], ['Leicester →', { right: '8px', top: '126px' }]]) {
		const note = el('span', 'diagram-note', text);
		Object.assign(note.style, style);
		canvas.append(note);
	}
	node.replaceChildren(canvas);

	// Kept from one update to the next, so a train slides on to its next
	// segment and a button keeps the keyboard's focus.
	const buttons = new Map(); // key -> button
	const render = (trains, picked) => {
		const keys = new Set(trains.map((train) => train.key));
		for (const [key, button] of buttons) {
			if (keys.has(key)) continue;
			button.remove();
			buttons.delete(key);
		}
		for (const train of trains) {
			const spot = spots[train.id];
			let button = buttons.get(train.key);
			if (!button) {
				button = el('button', 'diagram-train');
				button.type = 'button';
				button.dataset.pick = train.key;
				button.append(el('span', '', train.headcode));
				buttons.set(train.key, button);
				canvas.append(button);
			}
			Object.assign(button.style, { left: `${spot.x - spot.w / 2}px`, top: `${spot.y - TRAIN.height / 2}px`, width: `${spot.w}px` });
			button.dataset.kind = train.kind;
			button.dataset.direction = train.direction;
			button.setAttribute('aria-pressed', String(train.key === picked));
			button.setAttribute('aria-label', train.summary);
			button.title = train.summary;
		}
	};

	// On a narrow screen, start with Desborough in the middle.
	const home = () => {
		node.scrollLeft = PLACE_X[HOME] - node.clientWidth / 2;
	};
	return { render, home };
};
