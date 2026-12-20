// The log of unusual trains, from /api/unusual (see unusual.py): a section
// per day, newest first. How far back is kept in the URL (?days=365).
import { trainClass, el } from './lib/tracker.js';

const CELL = 'border-t border-rule py-1.5 pr-5 align-top last:pr-0 wide:pr-10';
const DEFAULT_DAYS = 30;

const longDate = (iso) =>
	new Date(`${iso}T12:00:00`).toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
const plural = (n, word) => `${n.toLocaleString('en-GB')} ${word}${n === 1 ? '' : 's'}`;
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

const lateness = (late) => (late == null ? null : late > 0 ? `${late} min late` : late < 0 ? `${-late} min early` : 'on time');

const trainRow = (train) => {
	const row = el('tr');
	const code = el('td', `${CELL} font-bold tracking-[0.03em] tabular-nums whitespace-nowrap`);
	const swatch = el('span', 'mr-2 inline-block size-3 bg-kind');
	swatch.dataset.kind = trainClass(train.headcode).kind;
	code.append(swatch, train.headcode);

	const route = el('td', CELL);
	route.append(el('span', 'block', train.origin ? `${train.origin} to ${train.destination}` : capital(train.kind)));
	const detail = [train.origin ? capital(train.kind) : null, train.operator, lateness(train.late)].filter(Boolean).join(', ');
	if (detail) route.append(el('span', 'block text-sm text-muted', capital(detail)));

	const why = el('td', CELL);
	why.append(...train.labels.map((label) => el('span', 'mr-1.5 mb-1 inline-block rounded-sm border border-rule px-1.5 text-sm whitespace-nowrap', label)));

	row.append(
		el('td', `${CELL} tabular-nums`, train.time.slice(11, 16)),
		code,
		route,
		why,
		el('td', `${CELL} text-sm text-muted`, `${capital(train.direction)}: ${train.places.join(', ')}`),
	);
	return row;
};

const daySection = (date, trains) => {
	const section = el('section', 'border-b border-rule py-6');
	section.append(el('h2', 'font-bold', longDate(date)));
	const wrap = el('div', 'mt-3 overflow-x-auto');
	// Fixed columns, so every day's table lines up with the others.
	const table = el('table', 'w-full min-w-200 table-fixed border-collapse text-left text-[0.9375rem]');
	const columns = el('colgroup');
	for (const width of ['w-16', 'w-24', 'w-[34%]', 'w-56', '']) columns.append(el('col', width));
	const head = el('tr', 'text-sm text-muted');
	for (const name of ['Time', 'Train', 'Service', 'Why', 'Seen at']) head.append(el('th', 'pb-1.5 pr-5 font-normal last:pr-0 wide:pr-10', name));
	const thead = el('thead');
	thead.append(head);
	const body = el('tbody');
	body.append(...trains.map(trainRow));
	table.append(columns, thead, body);
	wrap.append(table);
	section.append(wrap);
	return section;
};

document.addEventListener('DOMContentLoaded', () => {
	const summary = document.getElementById('summary');
	const empty = document.getElementById('empty');
	const daysBox = document.getElementById('days');
	const buttons = [...document.querySelectorAll('[data-days]')];

	const load = async (days) => {
		for (const button of buttons) button.setAttribute('aria-pressed', String(button.dataset.days === String(days)));
		summary.textContent = 'Loading';
		let log;
		try {
			const response = await fetch(`api/unusual?days=${days}`, { cache: 'no-store' });
			if (!response.ok) throw new Error(response.statusText);
			log = await response.json();
		} catch {
			summary.textContent = 'Could not load the log';
			return;
		}

		const byDate = new Map();
		for (const train of log.trains) {
			if (!byDate.has(train.date)) byDate.set(train.date, []);
			byDate.get(train.date).push(train);
		}
		daysBox.replaceChildren(...[...byDate].map(([date, trains]) => daySection(date, trains)));
		summary.textContent = log.first
			? `${plural(log.trains.length, 'unusual train')} in the last ${plural(log.days, 'day')}`
			: 'No trains recorded yet';
		empty.textContent = log.first
			? 'Nothing out of the ordinary in this time.'
			: 'No trains recorded yet. The log is worked out from the trains the backend records for Busy times.';
		empty.hidden = log.trains.length > 0;
	};

	const fromUrl = () => {
		const days = Number(new URLSearchParams(location.search).get('days'));
		return buttons.some((b) => Number(b.dataset.days) === days) ? days : DEFAULT_DAYS;
	};

	for (const button of buttons) {
		button.addEventListener('click', () => {
			const days = Number(button.dataset.days);
			const url = new URL(location.href);
			if (days === DEFAULT_DAYS) url.searchParams.delete('days');
			else url.searchParams.set('days', days);
			history.replaceState(null, '', url);
			load(days);
		});
	}
	load(fromUrl());
});
