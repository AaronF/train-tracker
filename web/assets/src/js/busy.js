// Busy times at each place on the map: a weekday x hour heatmap, trains a
// day, and the busiest hours, from /api/busy (see busy.py). Built to grow:
// each section is drawn by its own function from the one summary. The place
// and kind filters live in the URL (?place=Kettering&kind=freight), so a
// view can be bookmarked or shared.

const STEPS = 7; // shades in the heatmap ramp: --seq-0 (fewest) ... --seq-6 (most)

const el = (tag, className, text) => {
	const node = document.createElement(tag);
	if (className) node.className = className;
	if (text !== undefined) node.textContent = text;
	return node;
};

const hh = (hour) => String(hour).padStart(2, '0');
const hourSpan = (hour) => `${hh(hour)}:00–${hh((hour + 1) % 24)}:00`;
const one = (n) => n.toLocaleString('en-GB', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const shortDate = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
const FULL_DAY = { Mon: 'Monday', Tue: 'Tuesday', Wed: 'Wednesday', Thu: 'Thursday', Fri: 'Friday', Sat: 'Saturday', Sun: 'Sunday' };
const plural = (n, word) => `${n.toLocaleString('en-GB')} ${word}${n === 1 ? '' : 's'}`;

const shade = (avg, max) => (max > 0 ? Math.min(STEPS - 1, Math.floor((avg / max) * STEPS)) : 0);

document.addEventListener('DOMContentLoaded', () => {
	const coverage = document.getElementById('coverage');
	const empty = document.getElementById('empty');
	const charts = document.getElementById('charts');
	const heatmap = document.getElementById('heatmap');
	const tip = document.getElementById('tip');
	const heading = document.getElementById('heading');
	const placeFilter = document.getElementById('place_filter');
	const kindButtons = [...document.querySelectorAll('[data-kind-group]')];

	// --- Tooltip: one element, moved to whichever square is hovered or tapped.
	let tipFor = null;
	const showTip = (cell) => {
		tipFor = cell;
		tip.replaceChildren(el('strong', 'block', cell.dataset.title), el('span', 'block text-muted', cell.dataset.detail));
		tip.hidden = false;
		const box = cell.getBoundingClientRect();
		const width = tip.offsetWidth;
		const left = Math.max(8, Math.min(window.innerWidth - width - 8, box.left + box.width / 2 - width / 2));
		tip.style.left = `${left}px`;
		tip.style.top = `${box.top - tip.offsetHeight - 8}px`;
	};
	const hideTip = () => {
		tipFor = null;
		tip.hidden = true;
	};
	// Squares in any chart (the hour heatmap, the calendar) carry data-title.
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
	window.addEventListener('scroll', hideTip, { passive: true });

	// --- Sections ---------------------------------------------------------

	const drawCoverage = (s) => {
		coverage.textContent =
			`${plural(s.hours_covered, 'hour')} of data, ${shortDate(s.first)} to ${shortDate(s.last)} · ` +
			`${plural(s.trains, 'train')}`;
	};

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
		heading.textContent = `Busy times at ${s.place}`;
		document.title = `Busy times at ${s.place} · Train tracker`;
	};

	const drawHeatmap = (s) => {
		const max = Math.max(0, ...s.cells.flat().map((c) => c.avg ?? 0));
		const grid = el('div', 'heat-grid');
		grid.append(el('span'));
		for (let h = 0; h < 24; h += 1) grid.append(el('span', 'heat-hour', h % 3 === 0 ? hh(h) : ''));
		s.cells.forEach((row, d) => {
			const day = s.weekdays[d];
			grid.append(el('span', 'heat-day', day));
			row.forEach((c, h) => {
				const cell = el('span', 'heat-cell');
				cell.dataset.title = `${FULL_DAY[day]} ${hourSpan(h)}`;
				if (c.avg === null) {
					cell.classList.add('heat-none');
					cell.dataset.detail = 'No complete hour recorded yet';
				} else {
					cell.style.background = `var(--seq-${shade(c.avg, max)})`;
					cell.dataset.detail = `${one(c.avg)} trains, averaged over ${plural(c.hours, FULL_DAY[day])}`;
				}
				grid.append(cell);
			});
		});
		heatmap.replaceChildren(grid);
		const top = s.busiest[0];
		heatmap.setAttribute('aria-label', top
			? `Heatmap of trains an hour by weekday. Busiest: ${FULL_DAY[top.weekday]} ${hourSpan(top.hour)}, ${one(top.avg)} trains. Figures are in the table below.`
			: 'Heatmap of trains an hour by weekday. Figures are in the table below.');

		document.getElementById('legend_ramp').replaceChildren(
			...Array.from({ length: STEPS }, (_, i) => {
				const swatch = el('span', 'inline-block h-3 w-5');
				swatch.style.background = `var(--seq-${i})`;
				return swatch;
			}),
		);
		document.getElementById('legend_max').textContent = `${one(max)} an hour`;
	};

	const drawDays = (s) => {
		const max = Math.max(0, ...s.days.map((d) => d.avg ?? 0));
		const list = document.getElementById('day_bars');
		list.replaceChildren(
			...s.days.map((d) => {
				const row = el('li', 'grid grid-cols-[2.5rem_1fr] items-center gap-3 text-[0.9375rem] tabular-nums');
				row.append(el('span', 'text-muted', d.weekday));
				const track = el('span', 'flex items-center gap-2');
				if (d.avg === null) {
					track.append(el('span', 'text-sm text-muted', 'No data yet'));
				} else {
					const bar = el('span', 'day-bar');
					bar.style.width = `calc((100% - 9rem) * ${max ? d.avg / max : 0})`;
					track.append(bar, el('span', '', Math.round(d.avg).toLocaleString('en-GB')));
					if (!d.complete) track.append(el('span', 'text-xs text-muted', 'part day'));
				}
				row.append(track);
				return row;
			}),
		);
	};

	// The last year, a column per week (Monday first), shaded by trains that
	// day. Days with only part of their hours recorded are hatched, so an
	// outage doesn't read as a quiet day.
	const drawCalendar = (s) => {
		const byDate = new Map(s.calendar.map((d) => [d.date, d]));
		const max = Math.max(0, ...s.calendar.filter((d) => d.complete).map((d) => d.trains));
		const iso = (d) => `${d.getFullYear()}-${hh(d.getMonth() + 1)}-${hh(d.getDate())}`;
		const today = new Date();
		today.setHours(12, 0, 0, 0); // noon, so adding days never trips over a clock change
		const start = new Date(today);
		start.setDate(start.getDate() - ((start.getDay() + 6) % 7) - 52 * 7); // the Monday 52 weeks back

		const grid = el('div', 'cal-grid');
		grid.append(el('span'), ...['Mon', '', 'Wed', '', 'Fri', '', ''].map((d) => el('span', 'heat-day', d)));
		let lastMonth = -1;
		for (const week = new Date(start); week <= today; week.setDate(week.getDate() + 7)) {
			// A month name over the first week that starts in it.
			const month = week.getMonth();
			grid.append(el('span', 'cal-month', month !== lastMonth ? week.toLocaleDateString('en-GB', { month: 'short' }) : ''));
			lastMonth = month;
			for (let i = 0; i < 7; i += 1) {
				const day = new Date(week);
				day.setDate(day.getDate() + i);
				if (day > today) {
					grid.append(el('span'));
					continue;
				}
				const cell = el('span', 'cal-cell');
				const entry = byDate.get(iso(day));
				cell.dataset.title = day.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
				if (!entry) {
					cell.classList.add('cal-empty');
					cell.dataset.detail = 'No data';
				} else if (!entry.complete) {
					cell.classList.add('heat-none');
					cell.dataset.detail = `${plural(entry.trains, 'train')} in the ${plural(entry.hours, 'hour')} recorded (part of the day missing)`;
				} else {
					cell.style.background = `var(--seq-${shade(entry.trains, max)})`;
					cell.dataset.detail = plural(entry.trains, 'train') + (entry.hours < 24 ? ` (${entry.hours} hours recorded)` : '');
				}
				grid.append(cell);
			}
		}
		const calendar = document.getElementById('calendar');
		calendar.replaceChildren(grid);
		const busiest = s.calendar.filter((d) => d.complete).sort((a, b) => b.trains - a.trains)[0];
		calendar.setAttribute('aria-label', busiest
			? `Calendar of trains each day over the last year. Busiest day: ${shortDate(busiest.date)}, ${plural(busiest.trains, 'train')}.`
			: 'Calendar of trains each day over the last year. No complete days recorded yet.');

		document.getElementById('cal_legend_ramp').replaceChildren(
			...Array.from({ length: STEPS }, (_, i) => {
				const swatch = el('span', 'inline-block h-3 w-5');
				swatch.style.background = `var(--seq-${i})`;
				return swatch;
			}),
		);
		document.getElementById('cal_legend_max').textContent = max ? `${max.toLocaleString('en-GB')} a day` : 'No complete days yet';
	};

	const drawBusiest = (s) => {
		document.getElementById('busiest').replaceChildren(
			...s.busiest.map((b) => {
				const item = el('li', 'grid grid-cols-[7rem_8.5rem_auto] gap-x-3');
				item.append(el('span', '', FULL_DAY[b.weekday]), el('span', '', hourSpan(b.hour)), el('span', 'text-muted', `${one(b.avg)} trains`));
				return item;
			}),
		);
	};

	const drawTable = (s) => {
		const table = document.getElementById('heat_table');
		const head = el('tr');
		head.append(el('th', 'pr-3 pb-1 text-left font-normal text-muted', 'Day'));
		for (let h = 0; h < 24; h += 1) head.append(el('th', 'px-1.5 pb-1 text-right font-normal text-muted', hh(h)));
		head.append(el('th', 'pl-3 pb-1 text-right font-normal text-muted', 'Day total'));
		const rows = s.cells.map((row, d) => {
			const tr = el('tr', 'border-t border-rule');
			tr.append(el('th', 'py-1 pr-3 text-left font-normal', s.weekdays[d]));
			row.forEach((c) => tr.append(el('td', 'px-1.5 py-1 text-right', c.avg === null ? '–' : one(c.avg))));
			const total = s.days[d].avg;
			tr.append(el('td', 'py-1 pl-3 text-right font-bold', total === null ? '–' : `${Math.round(total)}${s.days[d].complete ? '' : '*'}`));
			return tr;
		});
		const thead = el('thead');
		thead.append(head);
		const tbody = el('tbody');
		tbody.append(...rows);
		const caption = el('caption', 'caption-bottom pt-2 text-left text-xs text-muted', 'Average trains an hour. * part of the day only.');
		table.replaceChildren(caption, thead, tbody);
	};

	// --- Loading ----------------------------------------------------------

	const params = new URLSearchParams(window.location.search);
	let state = { place: params.get('place') || 'Desborough', kind: params.get('kind') || 'all' };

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
			coverage.textContent = 'Couldn’t load the figures. Reload to try again.';
			return;
		}
		drawPlaces(s);
		if (!s.hours_covered) {
			coverage.textContent = 'No data yet';
			empty.textContent =
				'Nothing to show yet. Figures appear once the tracker has recorded a full hour, and it saves every 2 minutes.';
			empty.hidden = false;
			charts.hidden = true;
			return;
		}
		empty.hidden = true;
		charts.hidden = false;
		drawCoverage(s);
		drawHeatmap(s);
		drawDays(s);
		drawCalendar(s);
		drawBusiest(s);
		drawTable(s);
	};

	kindButtons.forEach((b) => b.addEventListener('click', () => load({ ...state, kind: b.dataset.kindGroup })));
	load(state);
});
