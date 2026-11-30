// Segment layout comes from web/segments.json, the same file the backend reads,
// so the dots and the backend's SEGxx ids can't drift apart.
document.addEventListener('DOMContentLoaded', async () => {
	const pad2 = (n) => String(n).padStart(2, '0');

	let layout;
	try {
		layout = await fetch('segments.json', { cache: 'no-cache' }).then((r) => r.json());
	} catch (err) {
		console.error('Could not load segments.json', err);
		return;
	}

	const lines = Object.entries(layout).map(([name, segments]) => ({
		node: document.getElementById(name),
		segments,
	}));

	// Build dots + a fast lookup
	const segmentMap = {};
	let segIndex = 0;

	for (const line of lines) {
		if (!line.node) {
			segIndex += line.segments.length; // keep SEGxx ids aligned with the backend
			continue;
		}
		const frag = document.createDocumentFragment();

		for (const _ of line.segments) {
			const id = `SEG${pad2(segIndex++)}`;
			const dot = document.createElement('div');
			dot.id = id;
			dot.className = 'segment block h-6 w-14 px-1 rounded-full bg-white text-sm leading-6 text-center text-black [&.active]:bg-green-300';
			frag.appendChild(dot);
			segmentMap[id] = dot; // build map as we go
		}
		line.node.appendChild(frag);
	}

	// --- MQTT ---
	const cfg = window.MQTT_CONFIG || {};
	if (!cfg.host || !cfg.port) {
		console.error('MQTT_CONFIG missing host/port');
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
		console.log('Connected to broker');
		// Backend publishes one topic per line: trains/segments/line_1 .. line_4
		client.subscribe('trains/segments/+', { qos: 0 });
	});

	// Optional: clear stale state before applying updates
	const clearAll = () => {
		for (const el of Object.values(segmentMap)) {
			el.classList.remove('active');
			el.textContent = '';
		}
	};

	client.on('message', (_topic, message) => {
		let data;
		try {
			data = JSON.parse(message.toString());
		} catch {
			console.error('Invalid JSON:', message.toString());
			return;
		}

		if (!data || typeof data !== 'object') return;

		// If payload is full-state, uncomment next line to avoid stale actives:
		// clearAll();

		const last_data_span = document.getElementById('last_data');
		if (last_data_span){
			last_data_span.textContent = new Date().today() + " @ " + new Date().timeNow();
		} else {
			console.log("Data received", new Date().today() + " @ " + new Date().timeNow());
		}

		for (const [key, value] of Object.entries(data)) {
			const el = segmentMap[key];
			if (!el) continue;

			const trains = Array.isArray(value?.trains) ? value.trains : [];
			if (trains.length > 0) {
				el.classList.add('active');
				el.textContent = String(trains[0]);
			} else {
				el.classList.remove('active');
				el.textContent = '';
			}
		}
	});

	// Clean up on page exit
	window.addEventListener('beforeunload', () => {
		try { client.end(true); } catch { }
	});
});

// For todays date;
Date.prototype.today = function () {
	return ((this.getDate() < 10) ? "0" : "") + this.getDate() + "/" + (((this.getMonth() + 1) < 10) ? "0" : "") + (this.getMonth() + 1) + "/" + this.getFullYear();
}

// For the time now
Date.prototype.timeNow = function () {
	return ((this.getHours() < 10) ? "0" : "") + this.getHours() + ":" + ((this.getMinutes() < 10) ? "0" : "") + this.getMinutes() + ":" + ((this.getSeconds() < 10) ? "0" : "") + this.getSeconds();
}