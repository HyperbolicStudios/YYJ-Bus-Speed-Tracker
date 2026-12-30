'use strict';

const endpoint = 'https://van-bsr-x-hqh8bagjgxa9eycg.westus3-01.azurewebsites.net/api/victoria/positions';
const $ = id => document.getElementById(id);
const clock = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/Vancouver', hour: 'numeric', minute: '2-digit', second: '2-digit',
});
const collator = new Intl.Collator('en-CA', {numeric: true, sensitivity: 'base'});
const mobile = matchMedia('(max-width:760px)');
const camera = [48.445, -123.373];
if (!window.L) {
  $('notice').textContent = 'The map library could not load. Tap refresh to retry.';
  $('notice').hidden = false;
  $('status').textContent = 'Offline';
  $('refreshButton').onclick = () => location.reload();
  throw new Error('Leaflet unavailable');
}
const map = L.map('map', {
  zoomControl: false, zoomSnap: 0.25, minZoom: 9, maxZoom: 19,
  maxBounds: [[47.95, -124.9], [49.25, -122.5]],
}).setView(camera, mobile.matches ? 12 : 12.75);
map.attributionControl.setPrefix(false);
L.tileLayer('https://api.mapbox.com/styles/v1/markedwardson/cmizdb25m005l01sl7lkgboa4/tiles/512/{z}/{x}/{y}?access_token=pk.eyJ1IjoibWFya2Vkd2FyZHNvbiIsImEiOiJjbDNjaml3bzcwNGgzM2Nva3QyNTh6ZGVrIn0.wEIplJjnGrgdPzAK0P8jnA', {
  tileSize: 512, zoomOffset: -1, maxZoom: 20,
  attribution: '&copy; <a href="https://www.mapbox.com/about/maps/">Mapbox</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · <a href="https://apps.mapbox.com/feedback/">Improve this map</a>',
}).addTo(map);

const markers = new Map();
const popup = L.popup({offset: [0, -18], autoPanPadding: [28, 58], maxWidth: 265});
let labels = {};
let fleet = [];
let fetched = 0;
let route = null;
let selected = null;
let loading = false;
let failed = false;

function el(tag, cls, value) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (value !== undefined) node.textContent = value;
  return node;
}

function tone(speed) {
  if (speed == null) return 'unknown';
  if (speed === 0) return 'stopped';
  if (speed < 30) return 'slow';
  return speed < 50 ? 'city' : 'fast';
}

function speedText(speed) {
  return speed == null ? 'No speed' : speed.toFixed(1) + ' km/h';
}

function routeName(code) {
  return labels[code] || (code ? 'Route ' + code : 'No route assigned');
}

function routeTag(code) {
  return el('span', 'route', code || '–');
}

function detail(bus) {
  const wrap = el('div');
  const heading = el('div', 'detail-head ' + tone(bus.speed));
  heading.append(routeTag(bus.route), el('span', '', routeName(bus.route)));
  const data = el('div', 'detail-data');
  if (bus.speed == null) data.textContent = 'Speed unavailable';
  else data.append(el('strong', '', bus.speed.toFixed(1)), el('span', '', 'km/h'));
  const time = el('div', 'detail-time');
  time.append(el('span', '', 'Bus ' + (bus.id || '—')),
    el('span', '', bus.time ? clock.format(bus.time * 1000) : 'GPS time unavailable'));
  wrap.append(heading, data, time);
  return wrap;
}

function showBus(bus) {
  collapse();
  if (selected !== null) map.closePopup();
  selected = bus.key;
  map.setView([bus.lat, bus.lon], Math.max(15, map.getZoom()), {animate: false});
  markers.get(bus.key)?.setZIndexOffset(1000).getElement().classList.add('selected');
  popup.setLatLng([bus.lat, bus.lon]).setContent(detail(bus)).openOn(map);
}

map.on('popupclose', () => {
  const marker = markers.get(selected);
  if (marker) {
    marker.setZIndexOffset(0);
    marker.getElement()?.classList.remove('selected');
  }
  selected = null;
});

function displayMarkers(buses) {
  const current = new Set(buses.map(b => b.key));
  if (!current.has(selected)) map.closePopup();
  for (const [key, marker] of markers) {
    if (!current.has(key)) {
      marker.remove();
      markers.delete(key);
    }
  }
  for (const bus of buses) {
    const point = [bus.lat, bus.lon];
    let marker = markers.get(bus.key);
    if (!marker) {
      const pin = el('span', 'pin', bus.route || '–');
      marker = L.marker(point, {
        icon: L.divIcon({className: 'bus-marker', html: pin, iconSize: [26, 26]}),
        riseOnHover: true,
      }).addTo(map);
      marker.on('click', () => showBus(marker.bus));
      markers.set(bus.key, marker);
    }
    marker.bus = bus;
    marker.setLatLng(point);
    const title = 'Route ' + (bus.route || '–') + ' · Bus ' + bus.id + ' · ' + speedText(bus.speed);
    const node = marker.getElement();
    node.setAttribute('aria-label', title);
    node.title = title;
    node.firstChild.className = 'pin ' + tone(bus.speed);
    node.firstChild.textContent = bus.route || '–';
    if (selected === bus.key) popup.setLatLng(point).setContent(detail(bus));
  }
}

function fit(buses) {
  map.closePopup();
  if (!buses.length) return map.setView(camera, mobile.matches ? 12 : 12.75);
  map.fitBounds(buses.map(b => [b.lat, b.lon]), {
    paddingTopLeft: [37, 45], paddingBottomRight: [57, 98], maxZoom: 15, animate: false,
  });
}

function collapse() {
  $('expand').setAttribute('aria-expanded', 'false');
  document.querySelector('aside').classList.remove('expanded');
}

function choose(code) {
  route = code;
  $('query').value = '';
  $('rows').scrollTop = 0;
  collapse();
  const buses = render();
  if (code === null) map.setView(camera, mobile.matches ? 12 : 12.75);
  else fit(buses);
}

function row(code, name, count, action) {
  const button = el('button', 'row');
  button.append(routeTag(code), el('span', 'row-name', name), el('span', 'total', count));
  button.addEventListener('click', action);
  return button;
}

function render() {
  const q = $('query').value.trim().toLowerCase();
  $('clearButton').hidden = !q;
  const matching = fleet.filter(bus => (route === null || bus.route === route) &&
    (!q || bus.route.toLowerCase().includes(q) || bus.id.includes(q)
      || routeName(bus.route).toLowerCase().includes(q)));
  const counts = new Map();
  for (const bus of matching) counts.set(bus.route, (counts.get(bus.route) || 0) + 1);
  const rows = document.createDocumentFragment();
  const browsing = route === null;
  const searchVehicles = browsing && q.length >= 3 && matching.some(bus => bus.id.includes(q)) &&
    !matching.some(bus => bus.route.toLowerCase() === q);
  $('backButton').hidden = browsing;
  document.querySelector('h2').textContent = browsing ? 'Routes' : 'Route ' + (route || '—');
  $('routeCount').textContent = browsing ? counts.size : matching.length + ' buses';
  $('summary').textContent = (browsing ? 'All routes' : 'Route ' + (route || '—')) +
    ' · ' + matching.length + (matching.length === 1 ? ' bus' : ' buses');
  if (browsing && !q) {
    const all = row('', 'All routes', fleet.length + ' buses', () => choose(null));
    all.classList.add('all', 'active');
    all.firstChild.innerHTML = '<svg aria-hidden="true"><use href="#layers"/></svg>';
    rows.append(all);
  }
  if (browsing) {
    const codes = [...counts.keys()].sort((a, b) => {
      if (!a || !b) return a ? -1 : 1;
      if (a.toLowerCase() === q) return -1;
      if (b.toLowerCase() === q) return 1;
      return collator.compare(a,b);
    });
    for (const code of codes) {
      if (q && !code.toLowerCase().includes(q) && !routeName(code).toLowerCase().includes(q)) continue;
      rows.append(row(code, routeName(code), counts.get(code), () => choose(code)));
    }
  }
  if (!browsing || searchVehicles) {
    const results = matching.filter(bus => !browsing || bus.id.includes(q));
    for (const bus of results.sort((a,b) => collator.compare(a.id,b.id))) {
      const button = row(bus.route, 'Bus ' + (bus.id || '—'), speedText(bus.speed), () => showBus(bus));
      button.lastChild.className = 'speed ' + tone(bus.speed);
      button.classList.toggle('active', selected === bus.key);
      rows.append(button);
    }
  }
  if (!matching.length) rows.append(el('p', 'empty', q ? 'No matching buses.' :
    (fetched ? 'No buses currently reporting.' : 'Waiting for a live update…')));
  // Keep the list's focus and scroll position while the fleet refreshes.
  const list = $('rows');
  const focus = [...list.children].indexOf(document.activeElement);
  const top = list.scrollTop;
  list.replaceChildren(rows);
  list.scrollTop = top;
  list.children[focus]?.focus({preventScroll: true});
  $('unreported').hidden = !matching.some(bus => bus.speed == null);
  displayMarkers(matching);
  return matching;
}

function status() {
  const age = Date.now() / 1000 - fetched;
  const expired = age > 300;
  if (expired && fleet.length) {
    fleet = [];
    render();
  }
  const live = !!fetched && !failed && age < 60;
  $('status').classList.toggle('live', live);
  $('status').title = fetched ? 'Updated ' + clock.format(fetched * 1000) + ' Pacific' : 'Connecting to BC Transit';
  $('status').textContent = live ? 'Live' : !fetched && !failed ? 'Connecting' : expired ? 'Offline' : 'Delayed';
  $('updated').textContent = fetched ? 'Updated ' + clock.format(fetched * 1000) : '';
  const message = !fetched && !failed ? '' : expired ? 'Live positions unavailable. Retrying…' :
    !live ? 'Showing last known positions · ' + clock.format(fetched * 1000) :
    !fleet.length ? 'No current bus positions reported.' : '';
  $('notice').textContent = message;
  $('notice').hidden = !message;
}

async function refresh() {
  if (loading || document.hidden) return;
  loading = true;
  $('refreshButton').classList.add('busy');
  try {
    const response = await fetch(endpoint, {cache:'no-store', signal:AbortSignal.timeout(10000)});
    if (!response.ok) throw new Error('No live snapshot');
    const data = await response.json();
    if (!Array.isArray(data.vehicles) || !Number.isFinite(data.fetched)) throw new Error('Invalid snapshot');
    if (data.fetched >= fetched) {
      fetched = data.fetched;
      fleet = data.vehicles.map((v, i) => ({...v, key:v.id || 'unknown-' + i, id:v.id || ''}));
      render();
    }
    failed = false;
  } catch {
    failed = true;
  } finally {
    loading = false;
    $('refreshButton').classList.remove('busy');
    status();
  }
}

$('fitButton').onclick = () => fit(render());
$('zoomIn').onclick = () => map.zoomIn();
$('zoomOut').onclick = () => map.zoomOut();
$('refreshButton').onclick = refresh;
$('backButton').onclick = () => choose(null);
$('query').oninput = () => { $('rows').scrollTop = 0; render(); };
$('clearButton').onclick = () => { $('query').value = ''; render(); $('query').focus(); };
$('expand').onclick = () => {
  const open = document.querySelector('aside').classList.toggle('expanded');
  $('expand').setAttribute('aria-expanded', String(open));
};
map.on('click', collapse);
new ResizeObserver(() => map.invalidateSize({pan:false})).observe($('mapArea'));
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
fetch('./routes.json').then(r => r.json()).then(routes => { labels = routes; render(); })
  .catch(() => { render(); });
refresh();
setInterval(refresh, 15000);
setInterval(status, 5000);
