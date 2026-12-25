// The Live page: the Desborough departure board, where every train is (a
// diagram or a map), the list of trains and the one picked. Picking a train
// anywhere picks it everywhere. What the lines are and the live connection are
// in lib/tracker.js; the two pictures are lib/diagram.js and lib/map.js.
import {
	HOME, trainClass, el, service, running, lateness, plural, heading, minutesUntil, bookedDirection,
	loadLayout, describeSegments, headcodeIn, connect,
} from './lib/tracker.js';
import { createDiagram } from './lib/diagram.js';
import { createMap } from './lib/map.js';

const ORDINALS = ['1st', '2nd'];
const RECENT_MS = 60_000; // how often to ask the web server for the last trains past
const RECENT_SHOWN = 5;
const PASSED_WITHIN_MS = 3 * 60 * 60 * 1000; // headcodes are reused, so an older one is another train

const CELL = 'border-b border-rule py-[0.4375rem] pr-3';
const VIEWS = ['list', 'diagram', 'map'];

const byId = (id) => document.getElementById(id);
const clockTime = (date) => date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
const weekday = (date, style) => date.toLocaleDateString('en-GB', { weekday: style });
const isToday = (date) => date.toDateString() === new Date().toDateString();
const lower = (text) => text.charAt(0).toLowerCase() + text.slice(1);

// "Between Kettering and Desborough" as it is, "Kettering" as "At Kettering".
const whereabouts = (train) => (train.atPlace ? `At ${train.location}` : train.location);

// Replaces what is in `parent`, keeping the keyboard's focus on the same train.
const swap = (parent, ...children) => {
	const key = parent.contains(document.activeElement) ? document.activeElement.dataset.pick : null;
	parent.replaceChildren(...children);
	if (key) parent.querySelector(`button[data-pick="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
};

const swatch = (kind) => {
	const node = el('span', 'size-3 flex-none bg-kind');
	node.dataset.kind = kind;
	node.setAttribute('aria-hidden', 'true');
	return node;
};

// --- Board ---

// The right-hand columns for a train still on its way: how long it will be and
// its time past Desborough, or how many segments away it is if that isn't known.
const boardWhen = (train) => {
	const { due, expected, late } = train.info || {};
	const time = expected || due;
	if (!time) return { time: plural(train.toHome, 'segment') };
	const minutes = minutesUntil(time);
	return { minutes: minutes > 0 ? minutes : null, word: expected && late > 0 ? 'Exp' : 'Due', time };
};

const boardRow = ({ position, key, headcode, direction, text, minutes, word, time, passing }) => {
	const item = el('li', 'contents');
	const row = el(key ? 'button' : 'div', 'board-row');
	if (key) {
		row.type = 'button';
		row.dataset.pick = key;
	}
	row.append(el('span', '', position));
	if (!headcode) {
		row.append(el('span', 'board-message', text));
	} else {
		const status = el('span', `board-time${passing ? ' text-led-green' : ''}`);
		if (word) status.append(el('span', 'max-wide:hidden', `${word} `));
		status.append(time);
		row.append(
			el('span', '', headcode),
			el('span', '', direction ? heading(direction) : ''),
			el('span', 'board-service', text),
			el('span', 'board-minutes', minutes ? `${minutes} min` : ''),
			status,
		);
	}
	item.append(row);
	return item;
};

// "21:01", or "Thu 21:01" on another day.
const boardDate = (date) => (isToday(date) ? clockTime(date) : `${weekday(date, 'short')} ${clockTime(date)}`);
const route = ({ from, to }) => (to ? `${from} to ${to}` : '');

document.addEventListener('DOMContentLoaded', async () => {
	const loaded = await loadLayout();
	if (!loaded) return;
	const segments = describeSegments(loaded);
	const wide = window.matchMedia('(min-width: 54rem)'); // --breakpoint-wide

	const occupied = new Map(); // SEGxx -> headcode
	let trainInfo = {}; // headcode -> { from, to, operator, due, expected, late, at, stops }
	let next = null; // the next train booked past Desborough
	let recent = []; // the last trains past Desborough, newest first
	const seenHere = new Map(); // headcode -> when this page saw it at Desborough
	let trains = []; // every train on the lines, nearest to Desborough first
	let picked = null; // key of the train somebody picked; null shows the nearest

	// --- Trains ---
	const readTrains = () => {
		const count = {};
		const now = Date.now();
		// In segment order, so that a headcode in two places keeps the same keys.
		return [...occupied].sort(([a], [b]) => a.localeCompare(b)).map(([id, headcode]) => {
			const segment = segments[id];
			const info = trainInfo[headcode];
			// A line is nearly always run one way, but not always: a train from
			// London can end its run in Corby's southbound platform.
			const direction = bookedDirection(info?.at) || segment.direction;
			const toHome = segment.toHome && direction !== segment.direction ? -segment.toHome : segment.toHome;
			count[headcode] = (count[headcode] || 0) + 1;
			const train = { ...segment, headcode, info, direction, toHome, ...trainClass(headcode), key: `${headcode} ${count[headcode]}` };
			train.when = whenHere(train);
			train.where = whereabouts(train);
			train.summary = [headcode, service(train) || train.type, train.where, running(train)].filter(Boolean).join(', ');
			if (toHome === 0) seenHere.set(headcode, now);
			return train;
		}).sort((a, b) => a.when.group - b.when.group || a.when.order - b.when.order || a.id.localeCompare(b.id));
	};

	const passedAt = (headcode) => {
		const since = Date.now() - PASSED_WITHIN_MS;
		const logged = recent.find((train) => train.headcode === headcode && Date.parse(train.time) > since);
		if (logged) return logged.time.slice(11, 16);
		const seen = seenHere.get(headcode);
		return seen > since ? clockTime(new Date(seen)) : null;
	};

	// Where a train is in its run past Desborough: there, on its way, gone by
	// or never coming. `group` and `order` put the nearest first.
	const whenHere = (train) => {
		const { info, toHome, direction, onBranch } = train;
		if (toHome === 0) return { group: 0, order: 0, text: 'Passing now' };
		// A train booked this way can be on the slow pair as far as Kettering.
		const booked = Boolean(info?.due);
		const coming = toHome === null ? booked && direction === 'down' : toHome > 0 && (booked || !info?.to);
		if (coming) {
			const { minutes, word, time } = boardWhen(train);
			const order = toHome ?? 50;
			if (!word) return { group: 1, order, text: `${time} away` };
			const at = `${word === 'Exp' ? 'expected' : 'due'} ${time}`;
			return { group: 1, order, text: minutes ? `In ${minutes} min, ${at}` : at.charAt(0).toUpperCase() + at.slice(1) };
		}
		if (toHome === null ? booked : toHome < 0) {
			const time = passedAt(train.headcode);
			return { group: 2, order: toHome === null ? 50 : -toHome, text: time ? `Passed at ${time}` : 'Passed' };
		}
		if (info?.to || onBranch) return { group: 3, order: 0, text: 'Doesn’t pass here', never: true };
		return { group: 3, order: 1, text: 'Not known', never: true };
	};

	// --- Desborough: a sentence and the board ---
	const boardRows = byId('board_rows');
	const NOUNS = { express: 'Express', stopping: 'Stopping train', freight: 'Freight', empty: 'Empty train', other: 'Train' };

	// Trains passing now, then the closest ones still on their way, from either
	// direction. Closeness is counted in segments, which are not all the same
	// length on the ground. The Mac and Android apps choose the same trains.
	const boardTrains = () => ({
		passing: trains.filter((train) => train.toHome === 0),
		approaching: trains.filter((train) => train.when.group === 1 && train.toHome > 0).slice(0, ORDINALS.length),
	});

	const renderBoard = () => {
		const { passing, approaching } = boardTrains();
		const rows = passing.map((train) => ({
			position: 'Now', ...train, text: service(train) || `${train.type}, ${train.line}`, time: 'Passing', passing: true,
		}));
		approaching.forEach((train, n) => {
			rows.push({ position: ORDINALS[n], ...train, text: service(train) || `${train.type}, ${train.line}`, ...boardWhen(train) });
		});

		const due = next?.due && Date.parse(next.due) > Date.now() ? new Date(next.due) : null;
		const last = recent[0];
		const quiet = !passing.length && !approaching.length;
		if (!passing.length) {
			const ranToday = last && isToday(new Date(last.time));
			const none = trains.length || !last || ranToday || (due && isToday(due)) ? 'No train passing' : 'No trains running today';
			rows.unshift({ position: 'Now', text: none });
		}
		if (quiet) {
			if (last) rows.push({ position: 'Last', ...last, text: route(last) || trainClass(last.headcode).type, time: boardDate(new Date(last.time)) });
			if (due) rows.push({ position: 'Next', ...next, text: route(next), time: boardDate(due) });
			if (!last && !due) rows.push({ position: ORDINALS[0], text: 'No train approaching' });
		}
		swap(boardRows, ...rows.map(boardRow));

		const say = [];
		if (passing.length === 1) say.push(`${NOUNS[passing[0].kind]} passing now, heading ${heading(passing[0].direction).toLowerCase()}.`);
		if (passing.length > 1) say.push(`${passing.length} trains passing now.`);
		if (approaching.length) {
			const { minutes, word, time } = boardWhen(approaching[0]);
			say.push(minutes ? `Next train in ${plural(minutes, 'minute')}.` : word ? 'Next train due now.' : `Next train is ${time} away.`);
		} else if (due) {
			say.push(`Next train booked at ${clockTime(due)}${isToday(due) ? '' : ` on ${weekday(due, 'long')}`}.`);
		} else if (!passing.length) {
			say.push('No trains nearby.');
		}
		byId('headline').textContent = say.join(' ');
	};

	// --- The list: a table on a wide screen, lines on a phone ---
	const lateCell = (late, className = '') => el('span', `${className} ${late > 0 ? 'font-bold' : ''}`, lateness(late) || 'No report yet');

	const tableRow = (train, on) => {
		const row = el('tr', 'cursor-pointer');
		row.dataset.pick = train.key;
		const code = el('th', 'border-b border-rule pr-3 text-left');
		code.scope = 'row';
		const button = el('button', 'flex min-h-13 w-full items-center gap-2 pl-2 font-bold tracking-[0.03em]');
		button.type = 'button';
		button.dataset.pick = train.key;
		button.setAttribute('aria-pressed', String(on));
		button.append(swatch(train.kind), train.headcode);
		code.append(button);
		const what = el('td', CELL);
		what.append(service(train) || train.type, el('span', 'block text-[0.8125rem] text-muted', service(train) ? `${train.short}, ${lower(train.where)}` : train.where));
		const running = el('td', `${CELL} last:pr-2`);
		running.append(lateCell(train.info?.late, typeof train.info?.late === 'number' ? '' : 'text-muted'));
		row.append(code, what, el('td', CELL, train.when.text), running);
		if (on) row.classList.add('picked');
		return row;
	};

	const listLine = ({ key, kind, headcode, title, below, right, late }) => {
		const item = el('li', 'border-b border-rule last:border-b-0');
		const line = el(key ? 'button' : 'div', 'flex min-h-16 w-full items-center gap-3 py-1.5 text-left');
		if (key) {
			line.type = 'button';
			line.dataset.pick = key;
		}
		const what = el('span', 'min-w-0 flex-1', title);
		what.append(el('span', 'block text-sm text-muted', below));
		const when = el('span', 'max-w-[45%] flex-none text-right', right);
		when.append(lateCell(late, `block text-sm ${late > 0 ? '' : 'text-muted'}`));
		line.append(swatch(kind), el('span', 'w-[2.625rem] flex-none font-bold tracking-[0.03em]', headcode), what, when);
		item.append(line);
		return item;
	};

	const renderList = () => {
		const none = trains.length === 0;
		byId('train_table').hidden = none;
		byId('quiet').hidden = !none || !recent.length;
		byId('train_list').hidden = none;
		if (none) {
			const last = recent[0] && new Date(recent[0].time);
			byId('train_count').textContent = last
				? `Last past ${HOME}, ${isToday(last) ? 'today' : weekday(last, 'long')}`
				: 'No trains on these lines right now';
			byId('list_heading').textContent = byId('train_count').textContent;
			const sameDay = recent.filter((train) => train.time.slice(0, 10) === recent[0].time.slice(0, 10));
			swap(byId('quiet'), ...sameDay.slice(0, RECENT_SHOWN).map((train) => listLine({
				headcode: train.headcode,
				kind: trainClass(train.headcode).kind,
				title: train.to ? `To ${train.to}` : trainClass(train.headcode).type,
				below: train.from ? `From ${train.from}` : `Heading ${heading(train.direction).toLowerCase()}`,
				right: train.time.slice(11, 16),
				late: train.late,
			})));
			return;
		}
		const shown = shownTrain();
		byId('train_count').textContent = trains.length === 1 ? '1 train' : `${trains.length} trains, nearest to ${HOME} first`;
		swap(byId('train_rows'), ...trains.map((train) => tableRow(train, train === shown)));

		// On a phone the board just above already has the first few.
		const { passing, approaching } = boardTrains();
		const others = trains.filter((train) => !passing.includes(train) && !approaching.includes(train));
		byId('list_heading').textContent = others.length ? 'Also on the line' : '';
		swap(byId('train_list'), ...others.map((train) => listLine({
			key: train.key,
			headcode: train.headcode,
			kind: train.kind,
			title: train.info?.to ? `To ${train.info.to}` : train.type,
			below: train.where,
			right: train.when.never ? '' : train.when.text,
			late: train.info?.late,
		})));
	};

	// --- The picked train: who it is, how it's running and where it calls ---
	const detail = byId('detail');
	const shownTrain = () => trains.find((train) => train.key === picked) || trains[0];

	const stopRow = (state, name, time = '') => {
		const row = el('li');
		row.dataset.state = state;
		row.append(el('span', '', name), el('span', 'whitespace-nowrap', time));
		return row;
	};

	// The stops in order, and Desborough where the train is booked past it. The
	// train itself is on a stop's own row while it is there, otherwise on a row
	// of its own between the last stop it passed and the next.
	const timeline = (train) => {
		const stops = (train.info.stops || []).map((stop, i, all) => ({
			...stop,
			time: stop.time && (i === 0 ? `dep ${stop.time}` : i === all.length - 1 ? `arr ${stop.time}` : stop.time),
			at: stop.time,
		}));
		if (train.info.due && !stops.some((stop) => stop.name === HOME)) {
			const clock = (time) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
			const start = clock(stops[0].at || '00:00');
			const since = (time) => (clock(time) - start + 1440) % 1440; // it may run past midnight
			const after = stops.findIndex((stop) => stop.at && since(stop.at) > since(train.info.due));
			stops.splice(after < 0 ? stops.length : after, 0, {
				name: HOME, time: train.info.due, passed: train.when.group === 2, here: train.when.group === 0,
			});
		}
		const rows = stops.map((stop) => stopRow(stop.passed ? 'passed' : stop.here ? 'now' : 'next', stop.name, stop.time));
		if (!stops.some((stop) => stop.here)) {
			const ahead = stops.findIndex((stop) => !stop.passed);
			rows.splice(ahead < 0 ? rows.length : ahead, 0, stopRow('now', train.where, 'now'));
		}
		const list = el('ol', 'stops');
		list.append(...rows);
		return list;
	};

	let drawn = ''; // what the panel last showed, so it is only redrawn when that changes
	const renderDetail = () => {
		const train = shownTrain();
		const mine = train?.key === picked;
		detail.hidden = !train;
		// A narrow screen shows it once a train has been picked.
		detail.classList.toggle('max-wide:hidden', !mine);
		const now = JSON.stringify([train, mine]);
		if (!train || now === drawn) return;
		drawn = now;

		const head = el('div', 'flex items-start gap-3');
		const title = el('div', 'min-w-0 flex-1');
		title.append(
			el('h2', 'text-[1.0625rem] leading-[1.25] font-bold', service(train) || train.type),
			el('p', 'mt-0.5 text-sm text-muted', [train.info?.operator, service(train) && train.type].filter(Boolean).join(', ')),
		);
		head.append(el('span', 'flex-none rounded-[2px] bg-kind px-[0.4375rem] py-[0.1875rem] font-bold tracking-[0.03em] text-white', train.headcode), title);
		if (mine) {
			const close = el('button', '-mt-2 -mr-2 size-10 flex-none text-xl leading-none text-muted hover:text-ink', '×');
			close.type = 'button';
			close.setAttribute('aria-label', 'Close');
			close.addEventListener('click', () => pick(null));
			head.append(close);
		}

		detail.dataset.kind = train.kind;
		detail.setAttribute('aria-live', mine ? 'polite' : 'off');
		const late = running(train);
		const parts = [head];
		if (late) parts.push(el('p', 'mt-3.5 text-xl leading-[1.25] font-bold', late));
		parts.push(el('p', `${late ? 'mt-0.5' : 'mt-3.5'} text-sm text-muted`, `${train.where}, ${train.line}`));
		if (train.info?.stops?.length) parts.push(timeline(train), el('p', 'mt-3 text-[0.8125rem] text-muted', 'Times are from the timetable.'));
		else parts.push(el('p', 'mt-4 text-sm text-muted', 'No timetable found for this train.'));
		detail.replaceChildren(...parts);
	};

	// --- Diagram, map or (on a phone) list ---
	const diagram = createDiagram(byId('diagram'), loaded);
	let map = null;
	let mapAsked = false;
	const asked = new URLSearchParams(window.location.search).get('view');
	let view = VIEWS.includes(asked) ? asked : null; // null: whichever suits the screen

	const viewNow = () => (wide.matches && view === 'list' ? 'diagram' : (view ?? (wide.matches ? 'diagram' : 'list')));

	const renderPictures = () => {
		const key = shownTrain()?.key;
		diagram.render(trains, key);
		map?.render(trains, key);
	};

	const showView = async () => {
		const now = viewNow();
		for (const button of document.querySelectorAll('[data-view]')) button.setAttribute('aria-pressed', String(button.dataset.view === now));
		// With no trains about a phone has only the list of the last ones.
		const quiet = seen && !trains.length && !wide.matches;
		byId('views').hidden = quiet;
		const wasHidden = byId('diagram').hidden;
		byId('diagram').hidden = quiet || now !== 'diagram';
		byId('map_view').hidden = quiet || now !== 'map';
		byId('trains').classList.toggle('max-wide:hidden', !quiet && now !== 'list');
		if (wasHidden && !byId('diagram').hidden) diagram.home();
		if (byId('map_view').hidden) return;
		if (map) {
			map.resize();
		} else if (!mapAsked) {
			mapAsked = true;
			try {
				map = await createMap(byId('map'), loaded, pick);
				renderPictures();
			} catch (err) {
				console.error('Could not load the map', err);
				byId('map').textContent = 'Couldn’t load the map of the line. Reload to try again.';
			}
		}
	};

	for (const button of document.querySelectorAll('[data-view]')) {
		button.addEventListener('click', () => {
			view = button.dataset.view;
			const url = new URL(window.location.href);
			url.searchParams.set('view', view);
			window.history.replaceState(null, '', url);
			showView();
		});
	}
	wide.addEventListener('change', showView);
	byId('show_all').addEventListener('click', () => map?.showAll());

	// --- Picking a train ---
	const pick = (key) => {
		picked = key;
		renderList();
		renderDetail();
		renderPictures();
		// The panel is under the pictures: bring it into view if it is off screen.
		if (key && detail.getBoundingClientRect().top > window.innerHeight - 140) {
			detail.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
		}
	};
	document.addEventListener('click', (e) => {
		const key = e.target.closest('[data-pick]')?.dataset.pick;
		if (key) pick(key);
	});

	// --- Live data ---
	let seen = false; // a segments message has arrived, so there is something to draw
	const render = () => {
		if (!seen) return;
		trains = readTrains();
		if (picked && !trains.some((train) => train.key === picked)) picked = null; // it has left
		byId('trains').hidden = false;
		renderBoard();
		renderList();
		renderDetail();
		renderPictures();
		showView();
	};

	const loadRecent = async () => {
		try {
			const response = await fetch(`api/recent?place=${HOME}`, { cache: 'no-store' });
			if (!response.ok) throw new Error(`HTTP ${response.status}`);
			recent = (await response.json()).trains;
		} catch (err) {
			console.error('Could not load the last trains', err); // the live trains don't need it
			return;
		}
		render();
	};

	showView();
	const live = connect({
		onSegments: (data) => {
			for (const [id, value] of Object.entries(data)) {
				if (!segments[id]) continue;
				const headcode = headcodeIn(value);
				if (headcode) occupied.set(id, headcode);
				else occupied.delete(id);
			}
			seen = true;
			render();
		},
		onInfo: (data) => {
			trainInfo = data;
			render();
		},
		onNext: (data) => {
			next = data;
			render();
		},
	});
	if (!live) return;
	loadRecent();
	setInterval(loadRecent, RECENT_MS);

	// Keeps the board clock moving.
	const tick = () => {
		byId('board_clock').textContent = new Date().toLocaleTimeString('en-GB');
	};
	tick();
	setInterval(tick, 1000);
});
