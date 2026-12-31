'use strict';

const endpoint = 'https://van-bsr-x-hqh8bagjgxa9eycg.westus3-01.azurewebsites.net/api/victoria/positions';
const $ = id => document.getElementById(id);
const clock = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/Vancouver', hour: 'numeric', minute: '2-digit', second: '2-digit',
});
const mobile = matchMedia('(max-width:760px)');
const camera = [48.445, -123.373];
if (!window.L) {
  $('notice').textContent = 'The map library could not load. Tap refresh to retry.';
  $('notice').hidden = false;
  $('updated').textContent = 'Offline';
  $('refreshButton').onclick = () => location.reload();
  throw new Error('Leaflet unavailable');
}
const map = L.map('map', {
  zoomControl: true, zoomSnap: 0.25, minZoom: 9, maxZoom: 19,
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
let selected = null;
let loading = false;
let failed = false;

function el(tag, cls, value) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (value !== undefined) node.textContent = value;
  return node;
}

// The original YYJ tracker interpolated between red, yellow, green and dark green.
function speedColour(speed) {
  if (speed == null) return '#aaa';
  if (speed < 20) return 'rgb(255,' + Math.round(speed / 20 * 255) + ',0)';
  if (speed < 40) {
    const f = (speed - 20) / 20;
    return 'rgb(' + Math.round(255 * (1 - f)) + ',' + Math.round(255 - 127 * f) + ',0)';
  }
  return 'rgb(0,' + Math.round(128 - Math.min(1, (speed - 40) / 40) * 28) + ',0)';
}

function speedText(speed) {
  return speed == null ? 'No speed' : speed.toFixed(1) + ' km/h';
}

function routeName(code) {
  return labels[code] || (code ? 'Route ' + code : 'No route assigned');
}

function detail(bus) {
  const wrap = el('div');
  const route = bus.route ? bus.route + ' · ' + routeName(bus.route) : 'No route assigned';
  wrap.append(el('strong', '', speedText(bus.speed)), el('div', '', route),
    el('div', '', 'Bus ' + (bus.id || '—')),
    el('div', '', bus.time ? clock.format(bus.time * 1000) : 'GPS time unavailable'));
  return wrap;
}

function showBus(bus) {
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
      const pin = el('span', 'pin');
      marker = L.marker(point, {
        icon: L.divIcon({className: 'bus-marker', html: pin, iconSize: [26, 26]}),
        riseOnHover: true,
      }).addTo(map);
      marker.on('click', () => showBus(marker.bus));
      if (!mobile.matches) marker.bindTooltip(() => speedText(marker.bus.speed), {direction: 'top', offset:[0,-6]});
      markers.set(bus.key, marker);
    }
    marker.bus = bus;
    marker.setLatLng(point);
    const title = 'Route ' + (bus.route || '–') + ' · Bus ' + bus.id + ' · ' + speedText(bus.speed);
    const node = marker.getElement();
    node.setAttribute('aria-label', title);
    node.title = title;
    node.firstChild.style.backgroundColor = speedColour(bus.speed);
    if (selected === bus.key) popup.setLatLng(point).setContent(detail(bus));
  }
}

function render() {
  $('unreported').hidden = !fleet.some(bus => bus.speed == null);
  displayMarkers(fleet);
}

function status() {
  const age = Date.now() / 1000 - fetched;
  const expired = age > 300;
  if (expired && fleet.length) {
    fleet = [];
    render();
  }
  const live = !!fetched && !failed && age < 60;
  $('updated').textContent = fetched ? 'Updated ' + clock.format(fetched * 1000) + ' Pacific' :
    failed ? 'Waiting for BC Transit' : 'Getting bus positions…';
  const message = !fetched && !failed ? '' : expired ? 'Live positions unavailable. Retrying…' :
    !live ? 'Showing last known positions · ' + clock.format(fetched * 1000) :
    !fleet.length ? 'No current bus positions reported.' : '';
  $('notice').textContent = message;
  $('notice').hidden = !message;
}

async function refresh() {
  if (loading || document.hidden) return;
  loading = true;
  $('refreshButton').textContent = 'Updating…';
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
    $('refreshButton').textContent = 'Update';
    status();
  }
}

$('refreshButton').onclick = refresh;
const menu = $('menu');
document.addEventListener('click', e => {
  if (!e.target.closest('summary')) menu.open = false;
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') menu.open = false;
});
new ResizeObserver(() => map.invalidateSize({pan:false})).observe($('mapArea'));
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
fetch('./routes.json').then(r => r.json()).then(routes => { labels = routes; render(); })
  .catch(() => { render(); });
refresh();
setInterval(refresh, 15000);
setInterval(status, 5000);
