// The log of unusual trains, from /api/unusual (see unusual.py): a section
// per day, newest first, with a button for each reason a train is in it. How
// far back is kept in the URL (?days=365).
import { trainClass, el, lateness, connect } from './lib/tracker.js';

const DEFAULT_DAYS = 7;
const DAYS_SHOWN = 3; // until "Show ..." is pressed or a reason picked
const VERY_LATE = 30; // minutes: worth pointing out
const PERIODS = { 7: 'this week', 30: 'in the last month', 365: 'in the last year' };
const PLACES = { W: 'Wellingborough', K: 'Kettering', D: 'Desborough', MH: 'Market Harborough', C: 'Corby' };

// The reasons (REASONS in unusual.py), the one that says most about a train first.
const HELP = {
	test: 'Measuring or inspecting the track. Headcodes 1Q, 2Q and 3Q.',
	'light engine': 'A locomotive running on its own. Headcodes starting 0.',
	'one-off': 'A special, or a train planned at short notice. A Z in the headcode.',
	unscheduled: 'No timetable matched it. Often another operator’s train on a diversion.',
	'new route': 'A passenger train between two places none has run between in the 4 weeks before.',
};
const HELP_ALL = 'Trains that don’t run here most weeks. Pick a reason to see only those.';

const CELL = 'border-b border-rule py-2 pr-3';
const noon = (iso) => new Date(`${iso}T12:00:00`);
const inWords = (iso, options) => noon(iso).toLocaleDateString('en-GB', options);
const clock = (train) => train.time.slice(11, 16);
const lower = (text) => text.charAt(0).toLowerCase() + text.slice(1);
const compass = (train) => (train.direction === 'down' ? 'North' : 'South');

const swatch = (train) => {
	const node = el('span', 'mr-2 inline-block size-3 flex-none bg-kind');
	node.dataset.kind = trainClass(train.headcode).kind;
	node.setAttribute('aria-hidden', 'true');
	return node;
};

// What to call a train and what else to say about it.
const describe = (train, labels) => {
	const [main, ...others] = Object.keys(HELP).filter((reason) => train.reasons.includes(reason));
	const kind = trainClass(train.headcode).kind;
	const oneOff = { empty: 'One-off empty train', freight: 'One-off freight', express: 'Special passenger train', stopping: 'Special passenger train' };
	const what = (main === 'one-off' && oneOff[kind]) || labels[main];
	// "One-off" and "light engine" together say nothing more than "light engine".
	const extra = others.filter((reason) => reason !== 'one-off').map((reason) => labels[reason]);
	const route = train.origin ? `${train.origin} to ${train.destination}` : null;
	return { what, route, extra };
};

const sentence = (parts) => parts.filter(Boolean).map((part, i) => (i ? lower(part) : part)).join(', ');

const tableRow = (train, labels) => {
	const { what, route, extra } = describe(train, labels);
	const row = el('tr');
	const code = el('th', `${CELL} text-left tracking-[0.03em] whitespace-nowrap`);
	code.scope = 'row';
	code.append(swatch(train), train.headcode);
	const about = el('td', CELL);
	const known = route || extra.length || train.reasons.includes('unscheduled');
	about.append(el('strong', 'block', what), el('span', 'text-sm text-muted', sentence([known ? route : 'Route not known', ...extra])));
	row.append(el('td', CELL, clock(train)), code, about, el('td', CELL, compass(train)));
	for (const place of Object.values(PLACES)) {
		const seen = train.places.includes(place);
		const cell = el('td', 'border-b border-rule text-center');
		const dot = el('span', `seen-dot${seen ? ' seen' : ''}`);
		dot.setAttribute('role', 'img');
		dot.setAttribute('aria-label', `${seen ? 'Seen' : 'Not seen'} at ${place}`);
		dot.title = dot.getAttribute('aria-label');
		cell.append(dot);
		row.append(cell);
	}
	row.append(el('td', `border-b border-rule py-2 pl-5${train.late >= VERY_LATE ? ' font-bold' : ''}`, lateness(train.late)));
	return row;
};

const listLine = (train, labels) => {
	const { what, route, extra } = describe(train, labels);
	const item = el('li', 'flex min-h-16 items-center gap-1 border-b border-rule py-1.5 last:border-b-0');
	const about = el('span', 'min-w-0 flex-1');
	const where = !route && train.places.length === 1 ? `${train.places[0]} only` : null;
	const late = train.late >= VERY_LATE ? lateness(train.late) : null;
	about.append(el('strong', 'block', what), el('span', 'text-sm text-muted', sentence([route || where, ...extra, late]) || 'Route not known'));
	const when = el('span', 'flex-none pl-2 text-right', clock(train));
	when.append(el('span', 'block text-sm text-muted', compass(train)));
	item.append(swatch(train), el('span', 'w-12.5 flex-none font-bold tracking-[0.03em]', train.headcode), about, when);
	return item;
};

const daySection = (date, trains, labels) => {
	const section = el('section', 'pt-4.5 wide:pt-6.5');
	const thisYear = date.slice(0, 4) === String(new Date().getFullYear());
	section.append(el('h2', 'mb-0.5 text-[1.0625rem] font-bold wide:mb-1.5', inWords(date, { weekday: 'long', day: 'numeric', month: 'long', ...(thisYear ? {} : { year: 'numeric' }) }).replace(',', '')));

	// Fixed columns, so every day's table lines up with the others.
	const table = el('table', 'train-table w-full table-fixed text-left max-wide:hidden');
	const head = el('tr', 'text-[0.8125rem] text-muted');
	const column = (className, text, full) => {
		const th = el('th', `border-b border-rule pt-1 pb-1.5 ${className}`);
		th.scope = 'col';
		if (full) {
			const short = el('abbr', 'no-underline', text);
			short.title = full;
			th.append(short);
		} else {
			th.textContent = text;
		}
		head.append(th);
	};
	column('w-[8%] pr-3 font-normal', 'Time');
	column('w-[11%] pr-3 font-normal', 'Train');
	column('w-[34%] pr-3 font-normal', 'What it was');
	column('w-[9%] pr-3 font-normal', 'Heading');
	for (const [short, place] of Object.entries(PLACES)) column(`w-[5%] text-center${short === 'D' ? ' font-bold text-ink' : ' font-normal'}`, short, place);
	column('w-[13%] pl-5 font-normal', 'Running');
	const thead = el('thead');
	thead.append(head);
	const body = el('tbody');
	body.append(...trains.map((train) => tableRow(train, labels)));
	table.append(thead, body);

	const list = el('ul', 'wide:hidden');
	list.append(...trains.map((train) => listLine(train, labels)));
	section.append(table, list);
	return section;
};

document.addEventListener('DOMContentLoaded', () => {
	connect(); // only for the status in the header
	const byId = (id) => document.getElementById(id);
	const [summary, reasons, help, empty, daysBox, more, select] = ['summary', 'reasons', 'help', 'empty', 'days', 'more', 'days_select'].map(byId);
	const buttons = [...document.querySelectorAll('[data-days]')];
	const choices = buttons.map((button) => Number(button.dataset.days));

	let log = null;
	let reason = null; // null: all of them
	let showAll = false;

	const drawSummary = () => {
		const count = log.trains.length;
		const latest = log.trains.find((train) => train.reasons.includes('test'));
		const parts = [count ? `${count.toLocaleString('en-GB')} ${PERIODS[log.days]}.` : `None ${PERIODS[log.days]}.`];
		if (latest) {
			const recent = Date.now() - Date.parse(latest.time) < 6 * 24 * 60 * 60 * 1000;
			const when = inWords(latest.date, recent ? { weekday: 'long' } : { day: 'numeric', month: 'long' });
			parts.push(`The latest test train went past at ${clock(latest)} on ${when}.`);
		}
		summary.textContent = log.first ? parts.join(' ') : 'No trains recorded yet.';
	};

	const drawReasons = () => {
		const counts = Object.keys(HELP).map((key) => [key, log.trains.filter((train) => train.reasons.includes(key)).length]);
		if (reason && !counts.some(([key, count]) => key === reason && count)) reason = null;
		const chip = (key, name, count) => {
			const button = el('button', 'chip', `${name} ${count.toLocaleString('en-GB')}`);
			button.type = 'button';
			button.dataset.reason = key ?? '';
			button.setAttribute('aria-pressed', String(key === reason));
			button.addEventListener('click', () => {
				reason = key;
				draw();
				reasons.querySelector(`[data-reason="${key ?? ''}"]`).focus();
			});
			return button;
		};
		reasons.replaceChildren(...(log.trains.length
			? [chip(null, 'All', log.trains.length), ...counts.filter(([, count]) => count).map(([key, count]) => chip(key, log.reasons[key], count))]
			: []));
		help.textContent = log.trains.length ? (reason ? HELP[reason] : HELP_ALL) : '';
	};

	const draw = () => {
		drawSummary();
		drawReasons();
		const byDate = new Map();
		for (const train of log.trains) {
			if (reason && !train.reasons.includes(reason)) continue;
			if (!byDate.has(train.date)) byDate.set(train.date, []);
			byDate.get(train.date).push(train);
		}
		const days = [...byDate];
		const shown = reason || showAll ? days : days.slice(0, DAYS_SHOWN);
		daysBox.replaceChildren(...shown.map(([date, trains]) => daySection(date, trains, log.reasons)));

		const rest = days.slice(shown.length).map(([date]) => date);
		more.hidden = rest.length === 0;
		if (rest.length) {
			const [to, from] = [rest[0], rest[rest.length - 1]];
			const sameMonth = from.slice(0, 7) === to.slice(0, 7);
			const start = inWords(from, sameMonth ? { day: 'numeric' } : { day: 'numeric', month: 'long' });
			const end = inWords(to, { day: 'numeric', month: 'long' });
			more.textContent = from === to ? `Show ${end}` : `Show ${start} to ${end}`;
		}

		empty.textContent = log.first
			? 'Nothing out of the ordinary in this time.'
			: 'No trains recorded yet. The log is worked out from the trains the tracker records for Busy times.';
		empty.hidden = log.trains.length > 0;
	};

	let wanted = null;
	const load = async (days) => {
		wanted = days;
		for (const button of buttons) button.setAttribute('aria-pressed', String(Number(button.dataset.days) === days));
		select.value = String(days);
		summary.textContent = 'Loading';
		let answer;
		try {
			const response = await fetch(`api/unusual?days=${days}`, { cache: 'no-store' });
			if (!response.ok) throw new Error(`HTTP ${response.status}`);
			answer = await response.json();
		} catch (err) {
			console.error('Could not load /api/unusual', err);
			summary.textContent = 'Couldn’t load the log.';
			empty.textContent = 'Couldn’t load the log. Reload to try again.';
			empty.hidden = false;
			return;
		}
		if (wanted !== days) return; // another choice was made while this loaded
		log = answer;
		showAll = false;
		draw();
	};

	const choose = (days) => {
		const url = new URL(window.location.href);
		if (days === DEFAULT_DAYS) url.searchParams.delete('days');
		else url.searchParams.set('days', days);
		window.history.replaceState(null, '', url);
		load(days);
	};
	for (const button of buttons) button.addEventListener('click', () => choose(Number(button.dataset.days)));
	select.addEventListener('change', () => choose(Number(select.value)));
	more.addEventListener('click', () => {
		showAll = true;
		draw();
	});

	const asked = Number(new URLSearchParams(window.location.search).get('days'));
	load(choices.includes(asked) ? asked : DEFAULT_DAYS);
});
