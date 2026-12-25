// Busy times at each place on the map, from /api/busy (see busy.py): the
// busiest and quietest hours, a weekday x hour table shaded by how busy each
// is, and the trains each day a month at a time. The place and kind filters
// live in the URL (?place=Kettering&kind=freight), so a view can be
// bookmarked or shared.
import { el, plural, connect } from './lib/tracker.js';

const STEPS = 7; // shades: --seq-0 (fewest) ... --seq-6 (most)
const BAR_HEIGHT = 118; // pixels, for the busiest day of the month

const hh = (hour) => String(hour % 24).padStart(2, '0');
const one = (n) => n.toLocaleString('en-GB', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const FULL_DAY = { Mon: 'Monday', Tue: 'Tuesday', Wed: 'Wednesday', Thu: 'Thursday', Fri: 'Friday', Sat: 'Saturday', Sun: 'Sunday' };
const noon = (iso) => new Date(`${iso}T12:00:00`);
const inWords = (iso, options) => noon(iso).toLocaleDateString('en-GB', options);

const shade = (avg, max) => (max > 0 ? Math.min(STEPS - 1, Math.floor((avg / max) * STEPS)) : 0);

// "8 to 9 in the morning", "11 in the morning to noon", "midnight to 8 in the morning".
const partOf = (hour) => (hour < 12 ? 'in the morning' : hour < 18 ? 'in the afternoon' : hour < 21 ? 'in the evening' : 'at night');
const hoursInWords = (from, to) => {
	const named = { 0: 'midnight', 12: 'noon', 24: 'midnight' };
	const start = named[from] ?? from % 12;
	const end = named[to] ?? to % 12;
	const [before, after] = [named[from] ? '' : partOf(from), named[to] ? '' : partOf(to)];
	return [start, before === after ? '' : before, 'to', end, after].filter((word) => word !== '').join(' ');
};

// The longest run of hours for which `test(hour)` is true: { from, to }, or null.
const longestRun = (test) => {
	let best = null;
	for (let from = 0; from < 24; from += 1) {
		let to = from;
		while (to < 24 && test(to)) to += 1;
		if (to > from && (!best || to - from > best.to - best.from)) best = { from, to };
	}
	return best;
};

const howMany = (avg) => {
	if (avg < 0.5) return 'Less than 1 train on average.';
	const trains = Math.round(avg);
	return `About ${plural(trains, 'train')}${trains > 1 ? `, one every ${Math.round(60 / avg)} minutes` : ''}.`;
};

document.addEventListener('DOMContentLoaded', () => {
	connect(); // only for the status in the header
	const byId = (id) => document.getElementById(id);
	const [message, charts, tip, placeFilter] = ['message', 'charts', 'tip', 'place_filter'].map(byId);
	const kindButtons = [...document.querySelectorAll('[data-kind-group]')];

	// --- Tooltip: one element, moved to whichever square is hovered or tapped.
	let tipFor = null;
	const showTip = (cell) => {
		tipFor = cell;
		tip.replaceChildren(el('strong', 'block', cell.dataset.title), el('span', 'block text-muted', cell.dataset.detail));
		tip.hidden = false;
		const box = cell.getBoundingClientRect();
		const width = tip.offsetWidth;
		tip.style.left = `${Math.max(8, Math.min(window.innerWidth - width - 8, box.left + box.width / 2 - width / 2))}px`;
		tip.style.top = `${box.top - tip.offsetHeight - 8}px`;
	};
	const hideTip = () => {
		tipFor = null;
		tip.hidden = true;
	};
	charts.addEventListener('pointerover', (e) => {
		const cell = e.target.closest('[data-title]');
		if (cell) showTip(cell);
		else hideTip();
	});
	charts.addEventListener('pointerleave', hideTip);
	charts.addEventListener('click', (e) => {
		const cell = e.target.closest('[data-title]');
		if (cell && cell !== tipFor) showTip(cell);
		else hideTip();
	});
	window.addEventListener('scroll', hideTip, { passive: true, capture: true });

	// --- Sections ---------------------------------------------------------

	// One button per place, south to north, from the API's list.
	const drawPlaces = (s) => {
		if (placeFilter.childElementCount !== s.places.length) {
			placeFilter.replaceChildren(
				...s.places.map((place) => {
					const button = el('button', 'filter-button', place);
					button.type = 'button';
					button.dataset.place = place;
					button.addEventListener('click', () => load({ ...state, place }));
					return button;
				}),
			);
		}
		placeFilter.querySelectorAll('[data-place]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.place === s.place)));
		byId('heading').textContent = `Busy times at ${s.place}`;
		document.title = `Busy times at ${s.place} · Train tracker`;
	};

	const drawExtremes = (s) => {
		const top = s.busiest[0];
		byId('busiest').textContent = top ? `${FULL_DAY[top.weekday]}, ${hoursInWords(top.hour, top.hour + 1)}` : 'None yet';
		byId('busiest_note').textContent = top ? howMany(top.avg) : 'No trains recorded so far.';

		// The hours that are empty all week; failing that, the longest empty
		// spell of one day; failing that, the hour with the fewest.
		const every = longestRun((h) => s.cells.every((row) => row[h].avg === 0));
		let words = every && ['Every day', every];
		if (!words) {
			const spells = s.cells
				.map((row, d) => [FULL_DAY[s.weekdays[d]], longestRun((h) => row[h].avg === 0)])
				.filter(([, run]) => run)
				.sort(([, a], [, b]) => b.to - b.from - (a.to - a.from));
			words = spells[0];
		}
		if (words) {
			byId('quietest').textContent = `${words[0]}, ${hoursInWords(words[1].from, words[1].to)}`;
			byId('quietest_note').textContent = 'None recorded so far.';
			return;
		}
		const [least] = s.cells
			.flatMap((row, d) => row.map((c, h) => ({ day: s.weekdays[d], h, avg: c.avg })))
			.filter((c) => c.avg !== null)
			.sort((a, b) => a.avg - b.avg);
		byId('quietest').textContent = `${FULL_DAY[least.day]}, ${hoursInWords(least.h, least.h + 1)}`;
		byId('quietest_note').textContent = howMany(least.avg);
	};

	const drawHeatmap = (s) => {
		const max = Math.max(0, ...s.cells.flat().map((c) => c.avg ?? 0));
		const head = el('tr');
		const column = (className, text) => {
			const th = el('th', className, text);
			th.scope = 'col';
			return th;
		};
		head.append(column('heat-day', 'Day'));
		for (let h = 0; h < 24; h += 1) head.append(column('', hh(h)));
		head.append(column('heat-total', 'Whole day'));

		const rows = s.cells.map((row, d) => {
			const day = s.weekdays[d];
			const tr = el('tr');
			const name = el('th', 'heat-day', day);
			name.scope = 'row';
			tr.append(name);
			row.forEach((c, h) => {
				const cell = el('td', 'heat-cell');
				cell.dataset.title = `${FULL_DAY[day]} ${hh(h)}:00 to ${hh(h + 1)}:00`;
				if (c.avg === null) {
					cell.classList.add('striped');
					cell.append(el('span', 'sr-only', 'No data'));
					cell.dataset.detail = 'No complete hour recorded yet';
				} else {
					if (c.avg > 0) {
						cell.dataset.step = shade(c.avg, max);
						cell.textContent = c.avg < 0.5 ? '<1' : Math.round(c.avg);
					} else {
						cell.append(el('span', 'sr-only', '0'));
					}
					cell.dataset.detail = `${one(c.avg)} trains, averaged over ${plural(c.hours, FULL_DAY[day])}`;
				}
				tr.append(cell);
			});
			const { avg, complete } = s.days[d];
			const total = el('td', 'heat-total', avg === null ? '–' : Math.round(avg).toLocaleString('en-GB'));
			if (avg !== null && !complete) {
				total.append(el('span', 'block text-xs font-normal text-muted', 'part day'));
			}
			tr.append(total);
			return tr;
		});
		const thead = el('thead');
		thead.append(head);
		const tbody = el('tbody');
		tbody.append(...rows);
		byId('heatmap').replaceChildren(thead, tbody);
		byId('gaps_note').hidden = !s.cells.flat().some((c) => c.avg === null);
	};

	// The trains each day, a month at a time. Days with only part of their
	// hours recorded are striped, so an outage doesn't read as a quiet day.
	let month = null; // YYYY-MM on show; null for the latest
	const drawMonth = (s) => {
		const months = [...new Set(s.calendar.map((d) => d.date.slice(0, 7)))];
		if (!months.includes(month)) month = months[months.length - 1];
		const at = months.indexOf(month);
		const name = (iso) => inWords(`${iso}-01`, { month: 'long', ...(iso.slice(0, 4) === s.last.slice(0, 4) ? {} : { year: 'numeric' }) });
		byId('month_heading').textContent = `Each day in ${name(month)}`;
		byId('coverage').textContent = `${plural(s.trains, 'train')} recorded since ${inWords(s.first, { day: 'numeric', month: 'long', ...(s.first.slice(0, 4) === s.last.slice(0, 4) ? {} : { year: 'numeric' }) })}`;
		byId('months').hidden = months.length < 2;
		[['month_before', at - 1, '←'], ['month_after', at + 1, '→']].forEach(([id, i, arrow]) => {
			const button = byId(id);
			button.hidden = !months[i];
			const label = name(months[i] ?? month);
			button.textContent = arrow === '←' ? `${arrow} ${label}` : `${label} ${arrow}`;
			button.onclick = () => {
				month = months[i];
				drawMonth(s);
			};
		});

		const days = s.calendar.filter((d) => d.date.startsWith(month));
		const byDate = new Map(days.map((d) => [d.date, d]));
		const [first, last] = [days[0], days[days.length - 1]].map((d) => Number(d.date.slice(8)));
		const top = Math.max(1, ...days.map((d) => d.trains));
		const list = byId('month_days');
		list.style.setProperty('--days', Math.max(24, last - first + 1));
		const items = [];
		for (let day = first; day <= last; day += 1) {
			const iso = `${month}-${String(day).padStart(2, '0')}`;
			const entry = byDate.get(iso);
			const item = el('li');
			item.dataset.title = inWords(iso, { weekday: 'long', day: 'numeric', month: 'long' });
			if (!entry) {
				item.dataset.detail = 'No data';
				item.append(el('span', 'text-sm text-muted', '–'));
			} else {
				item.dataset.detail = plural(entry.trains, 'train') + (entry.complete ? '' : ` in the ${plural(entry.hours, 'hour')} recorded`);
				const bar = el('span', `day-bar${entry.complete ? '' : ' striped'}`);
				bar.style.height = `${Math.max(2, Math.round((entry.trains / top) * BAR_HEIGHT))}px`;
				item.append(el('span', 'text-sm', entry.trains.toLocaleString('en-GB')), bar);
			}
			const label = el('span', 'day-name', inWords(iso, { weekday: 'short' }));
			label.append(el('br'), String(day));
			item.append(label);
			items.push(item);
		}
		list.replaceChildren(...items);
		byId('striped_note').hidden = days.every((d) => d.complete);
		const scroller = byId('month_scroll');
		scroller.scrollLeft = scroller.scrollWidth; // a phone starts at the latest day
	};

	// --- Loading ----------------------------------------------------------

	const params = new URLSearchParams(window.location.search);
	let state = { place: params.get('place') || 'Desborough', kind: params.get('kind') || 'all' };

	const say = (text) => {
		message.textContent = text;
		message.hidden = false;
		charts.hidden = true;
	};

	const load = async (next) => {
		state = next;
		const query = new URLSearchParams({ place: state.place, kind: state.kind });
		window.history.replaceState(null, '', `?${query}`);
		kindButtons.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.kindGroup === state.kind)));
		hideTip();
		let s;
		try {
			const response = await fetch(`api/busy?${query}`, { cache: 'no-store' });
			// A place or kind the API doesn't know (an old or mistyped link): start over.
			if (response.status === 400 && (state.place !== 'Desborough' || state.kind !== 'all')) {
				return load({ place: 'Desborough', kind: 'all' });
			}
			if (!response.ok) throw new Error(`HTTP ${response.status}`);
			s = await response.json();
		} catch (err) {
			console.error('Could not load /api/busy', err);
			say('Couldn’t load the figures. Reload to try again.');
			return;
		}
		if (state !== next) return; // another button was pressed while this loaded
		drawPlaces(s);
		if (!s.hours_covered) {
			say('Nothing to show yet. Figures appear once the tracker has recorded a full hour, and it saves every 2 minutes.');
			return;
		}
		message.hidden = true;
		charts.hidden = false;
		drawExtremes(s);
		drawHeatmap(s);
		drawMonth(s);
	};

	kindButtons.forEach((b) => b.addEventListener('click', () => load({ ...state, kind: b.dataset.kindGroup })));
	load(state);
});
