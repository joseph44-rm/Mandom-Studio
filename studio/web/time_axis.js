// 微秒计数器展开、时间坐标与波形抽样。浏览器和 Node 回归测试共用。
function createTimeAxis(frames, hz, checkpoints = []) {
  const times = [];
  const breaks = new Set();
  const marks = [];
  const wanted = new Set(checkpoints);
  let elapsed = 0;
  let prev;
  for (const [i, frame] of frames.entries()) {
    const raw = frame.timestamp_us ?? Math.round(frame.t * 1000);
    if (i) {
      let delta = raw - prev;
      if (delta < -0x80000000) delta += 0x100000000;
      if (delta <= 0 || delta > 1.5e6 / Math.max(1, hz)) breaks.add(i);
      elapsed += Math.max(0, delta);
    }
    prev = raw;
    if (wanted.has(raw)) marks.push(i);
    times.push(elapsed / 1000);
  }
  const duration = elapsed / 1000;
  const ratio = i => duration ? times[i] / duration : 0;

  // 返回不晚于 t 的最后一帧，播放跨越断层时停留在最后一个有效采样。
  function at(t) {
    let lo = 0, hi = times.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (times[mid] <= t) lo = mid + 1;
      else hi = mid;
    }
    return Math.max(0, lo - 1);
  }
  function nearest(fraction) {
    const t = fraction * duration, i = at(t);
    return i + 1 < times.length && t - times[i] > times[i + 1] - t ? i + 1 : i;
  }

  // 同一像素列依时间顺序发出首、最小、最大、末点。断层和缺测值切断折线。
  function trace(values, width, emit, view) {
    let first = -1, last, min, max, column;
    let move = true;
    function point(i) {
      emit(i, move);
      move = false;
    }
    function flush() {
      if (first < 0) return;
      point(first);
      const a = Math.min(min, max), b = Math.max(min, max);
      if (a > first && a < last) point(a);
      if (b > a && b < last) point(b);
      if (last > first) point(last);
      first = -1;
    }
    const start = view ? at(view.start) : 0;
    const end = view ? Math.min(values.length, at(view.start + view.span) + 2) : values.length;
    for (let i = start; i < end; i++) {
      if (!Number.isFinite(values[i]) || breaks.has(i)) {
        flush();
        move = true;
        if (!Number.isFinite(values[i])) continue;
      }
      const x = Math.floor((view ? view.ratio(i) : ratio(i)) * width);
      if (x !== column) flush();
      if (first < 0) {
        column = x;
        first = min = max = i;
      }
      if (values[i] < values[min]) min = i;
      if (values[i] > values[max]) max = i;
      last = i;
    }
    flush();
  }
  return { times, marks, duration, ratio, at, nearest, trace };
}
// 示波器只改变可视时间区间，底部的全局时间轴和所有帧下标保持不变。
function createScopeWindow(axis, saved = {}) {
  const { duration, times } = axis;
  const valid = i => Number.isInteger(i) && i >= 0 && i < times.length;
  const view = {
    start: 0, span: duration,
    a: valid(saved?.a) ? saved.a : null, b: valid(saved?.b) ? saved.b : null,
    ratio: i => view.span ? (times[i] - view.start) / view.span : 0,
    nearest: x => axis.nearest(duration ? (view.start + x * view.span) / duration : 0),
    reset: () => set(0, duration),
    pan: delta => set(view.start + delta, view.span),
    zoom(x, factor) {
      const span = limit(view.span * factor);
      set(view.start + (view.span - span) * x, span);
    },
    follow(time) {
      if (time < view.start || time > view.start + view.span) set(time - view.span / 2, view.span);
    },
    measure(values) {
      if (!valid(view.a) || !valid(view.b)) return null;
      const dt = Math.abs(times[view.b] - times[view.a]);
      const a = values?.[view.a], b = values?.[view.b];
      return { dt, hz: dt ? 1000 / dt : null,
        dy: Number.isFinite(a) && Number.isFinite(b) ? b - a : null };
    },
  };
  function limit(span) {
    return Math.min(duration, Math.max(0.001, span));
  }
  function set(start, span) {
    view.span = limit(span);
    view.start = Math.max(0, Math.min(duration - view.span, start));
  }
  if (Number.isFinite(saved?.start) && Number.isFinite(saved?.span) && saved.span > 0) {
    set(saved.start, saved.span);
  }
  return view;
}
if (typeof module !== "undefined") {
  module.exports = createTimeAxis;
  module.exports.createScopeWindow = createScopeWindow;
}
