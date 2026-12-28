'use strict';

// Chart inputs are signed 0..4 movement bands, not prices. A gap discards
// the entire run. No padding, random samples, forecasts, or browser feed.
function marketSeries(trace) {
  const movement = [], momentum = [], trend = [], alignment = [], activity = [];
  let level = 0, fast = 0, slow = 0, first = 1;
  let agreed = 0, changed = 0;
  for (let i = 0; i < trace.length; ++i) {
    const [time, band] = trace[i];
    // The oldest point is an anchor, even after the bounded series rolls.
    if (!i) { movement.push(0); continue; }
    level += band;
    movement.push(level);
    fast += (level - fast) * .5;
    slow += (level - slow) * .2;
    trend.push(fast - slow);
    while (first < i && trace[first][0] <= time - 5000) ++first;
    let net = 0, travel = 0, up = 0, down = 0;
    for (let j = first; j <= i; ++j) {
      const step = trace[j][1];
      net += step;
      travel += Math.abs(step);
      if (step > 0) up++;
      if (step < 0) down++;
    }
    agreed = Math.max(up, down);
    changed = up + down;
    momentum.push(travel ? Math.round(net * 100 / travel) : 0);
    alignment.push(changed ? agreed / changed : 0);
    activity.push(Math.abs(band));
  }
  const last = a => a[a.length - 1] || 0;
  const strength = last(momentum);
  const slope = last(trend);
  const average = activity.slice(first - 1).reduce((a, b) => a + b, 0) /
    Math.max(1, trace.length - first);
  const values = activity.length ? [
    strength > 0 ? '+' + strength : String(strength).replace('-', '−'),
    slope > .2 ? 'Rising' : slope < -.2 ? 'Falling' : 'Flat',
    changed ? agreed + ' / ' + changed : 'Flat',
    average === 0 ? 'Flat' : average < 1.6 ? 'Low' : average < 2.8 ? 'Medium' : 'High'
  ] : ['—','—','—','—'];
  return {movement, momentum, trend, alignment, activity, values};
}

// Round only the joins between observed points. Control points stay inside
// the endpoints' vertical bounds, so the curve cannot manufacture extremes.
function lineShape(values, width, height, domain) {
  if (!values.length) return null;
  const [min, max] = domain || [Math.min(...values), Math.max(...values)];
  const scaleY = value => min === max ? height / 2 :
    +(6 + (max - value) / (max - min) * (height - 12)).toFixed(2);
  const dx = (width - 2) / Math.max(1, values.length - 1);
  let y = scaleY(values[0]);
  let d = 'M1 ' + y;
  for (let i = 1; i < values.length; i++) {
    const x = +(1 + i * dx).toFixed(2);
    const arm = Math.min(13, dx * .44);
    const next = scaleY(values[i]);
    d += ' C' + (x - dx + arm).toFixed(2) + ' ' + y + ' ' +
      (x - arm).toFixed(2) + ' ' + next + ' ' + x + ' ' + next;
    y = next;
  }
  return {line:d, fill:d + ' L' + (width - 1) + ' ' + height + ' H1 Z', y};
}

function createCharts(get) {
  let key;
  function plot(name, points, domain) {
    const main = name === 'movement';
    const height = main ? 86 : 36;
    const shape = points.length > 1 ? lineShape(points, main ? 340 : 148, height, domain) : null;
    get(name + 'Line').setAttribute('d', shape?.line || '');
    get(name + 'Area').setAttribute('d', shape?.fill || '');
    get(name + 'Point').hidden = !shape;
    if (shape) get(name + 'Point').style.setProperty('top', shape.y / height * 100 + '%');
  }
  return function render(trace) {
    const nextKey = trace.length ? trace.length + ':' + trace[trace.length - 1][0] : 'none';
    if (nextKey === key) return;
    key = nextKey;
    const data = marketSeries(trace);
    plot('movement', data.movement);
    plot('momentum', data.momentum.slice(-22), [-100, 100]);
    plot('trend', data.trend.slice(-22));
    plot('alignment', data.alignment.slice(-22), [0, 1]);
    const recent = data.activity.slice(-22);
    const bars = get('activityBars');
    // Grow one bar per observation. Once full, reuse the nodes so the
    // previous bars tween to their new heights, instead of flashing from 0.
    if (bars.children.length > recent.length) bars.replaceChildren();
    recent.forEach((value, i) => {
      if (!bars.children[i]) bars.append(document.createElement('i'));
      bars.children[i].style.setProperty('--h', (value ? value * 24 : 4) + '%');
    });
    const names = ['momentum','trend','alignment','activity'];
    names.forEach((name,i) => { get(name + 'Value').textContent = data.values[i]; });
    get('plot').classList.toggle('empty', trace.length < 2);
    get('plot').setAttribute('aria-label', trace.length > 1 ?
      'Relative movement over ' + trace.length + ' samples. Trend: ' + data.values[1] :
      'Waiting for market samples');
  };
}
