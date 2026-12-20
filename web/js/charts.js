/* Pulse Monitor · lightweight SVG line charts (no dependencies) */
(function () {
  'use strict';

  let gradientUid = 0;
  const NUMBER_LOCALE = 'el-GR';

  const RATE_UNITS = [1, 1024, 1024 ** 2, 1024 ** 3, 1024 ** 4];
  const RATE_STEPS = [
    1, 1.2, 1.6, 2, 2.4, 3.2, 4, 4.8, 6.4, 8, 9.6, 12, 16, 20, 24, 32, 40, 48, 64, 80, 96,
    128, 160, 192, 256, 320, 384, 512, 640, 768, 1024,
  ];

  function niceRateMax(maxValue) {
    const target = Math.max(maxValue * 1.12, 512);
    let scale = 1;
    for (const unit of RATE_UNITS) {
      if (target >= unit) scale = unit;
    }
    const fraction = target / scale;
    const step = RATE_STEPS.find((candidate) => fraction <= candidate) || 1024;
    return step * scale;
  }

  function formatRateAxis(value) {
    if (!(value > 0.5)) return '0';
    if (value >= 1024 ** 3) return formatUnit(value / 1024 ** 3, 'G') + '/s';
    if (value >= 1024 ** 2) return formatUnit(value / 1024 ** 2, 'M') + '/s';
    if (value >= 1024) return formatUnit(value / 1024, 'K') + '/s';
    return Math.round(value).toLocaleString(NUMBER_LOCALE) + ' B/s';
  }

  function formatUnit(scaled, suffix) {
    const rounded = Math.round(scaled * 10) / 10;
    const digits = scaled >= 100 ? 0 : Number.isInteger(rounded) ? 0 : 1;
    return (
      scaled.toLocaleString(NUMBER_LOCALE, {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      }) + suffix
    );
  }

  function smoothPath(points) {
    if (points.length === 0) return '';
    if (points.length === 1) {
      return `M${points[0].x.toFixed(2)},${points[0].y.toFixed(2)}`;
    }
    let d = `M${points[0].x.toFixed(2)},${points[0].y.toFixed(2)}`;
    const tension = 0.2;
    for (let i = 0; i < points.length - 1; i += 1) {
      const p0 = points[Math.max(i - 1, 0)];
      const p1 = points[i];
      const p2 = points[i + 1];
      const p3 = points[Math.min(i + 2, points.length - 1)];
      const c1x = p1.x + (p2.x - p0.x) * tension;
      const c2x = p2.x - (p3.x - p1.x) * tension;
      // Clamp control points between the two endpoints so the curve never
      // overshoots into neighbouring values (or outside the plot area).
      const lo = Math.min(p1.y, p2.y);
      const hi = Math.max(p1.y, p2.y);
      const c1y = Math.min(hi, Math.max(lo, p1.y + (p2.y - p0.y) * tension));
      const c2y = Math.min(hi, Math.max(lo, p2.y - (p3.y - p1.y) * tension));
      d += ` C${c1x.toFixed(2)},${c1y.toFixed(2)} ${c2x.toFixed(2)},${c2y.toFixed(2)} ${p2.x.toFixed(2)},${p2.y.toFixed(2)}`;
    }
    return d;
  }

  class LineChart {
    constructor(container, options) {
      this.container = container;
      this.options = Object.assign(
        {
          series: [],
          kind: 'percent',
          fixedMax: null,
          compact: false,
          capacity: 60,
          area: true,
        },
        options
      );
      this.capacity = this.options.capacity;
      this.data = [];
      this._frame = 0;
      this._onResize = () => {
        if (this._frame) return;
        this._frame = requestAnimationFrame(() => {
          this._frame = 0;
          this.render();
        });
      };
      if (typeof ResizeObserver !== 'undefined') {
        this._observer = new ResizeObserver(this._onResize);
        this._observer.observe(container);
      }
      this.render();
    }

    setCapacity(capacity) {
      this.capacity = Math.max(2, Math.floor(capacity));
      this.render();
    }

    setData(points) {
      this.data = points.slice(-this.capacity);
      this.render();
    }

    render() {
      const width = Math.round(this.container.clientWidth);
      const height = Math.round(this.container.clientHeight);
      if (width < 12 || height < 12) return;

      const { series, kind, fixedMax, compact, area } = this.options;
      const padL = compact ? 0 : kind === 'rate' ? 52 : 40;
      const padR = compact ? 3 : 10;
      const padT = compact ? 6 : 12;
      const padB = compact ? 4 : 10;
      const plotW = Math.max(10, width - padL - padR);
      const plotH = Math.max(10, height - padT - padB);

      let rawMax = 0;
      let index = 0;
      for (const point of this.data) {
        for (const value of point) {
          if (Number.isFinite(value) && value > rawMax) rawMax = value;
        }
        index += 1;
      }
      const yMax = fixedMax != null ? fixedMax : kind === 'rate' ? niceRateMax(rawMax) : Math.max(rawMax * 1.15, 1);

      const baseline = padT + plotH;
      const project = (value, slot) => {
        const clamped = Math.min(Math.max(Number(value) || 0, 0), yMax);
        const x = padL + (slot / (this.capacity - 1)) * plotW;
        const y = padT + plotH * (1 - clamped / yMax);
        return { x, y };
      };

      const defs = [];
      const layers = [];
      const offset = this.capacity - this.data.length;

      series.forEach((entry, seriesIndex) => {
        const color = entry.color;
        const points = [];
        this.data.forEach((point, pointIndex) => {
          points.push(project(point[seriesIndex] || 0, offset + pointIndex));
        });
        if (points.length === 0) return;

        const linePath = smoothPath(points);
        const useArea = area && !compact ? entry.fill !== false : Boolean(entry.fill);
        if (useArea && points.length > 1) {
          gradientUid += 1;
          const gradId = `pulseGrad${gradientUid}`;
          const topOpacity = entry.opacity != null ? entry.opacity : compact ? 0.3 : 0.24;
          defs.push(
            `<linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">` +
              `<stop offset="0" stop-color="${color}" stop-opacity="${topOpacity}"/>` +
              `<stop offset="1" stop-color="${color}" stop-opacity="0"/>` +
              `</linearGradient>`
          );
          const first = points[0];
          const last = points[points.length - 1];
          const areaPath =
            `${linePath} L${last.x.toFixed(2)},${baseline.toFixed(2)} L${first.x.toFixed(2)},${baseline.toFixed(2)} Z`;
          layers.push(`<path d="${areaPath}" fill="url(#${gradId})" class="chart-area"/>`);
        }
        layers.push(
          `<path d="${linePath}" class="chart-line${entry.thin ? ' thin' : ''}" stroke="${color}" ` +
            `style="filter: drop-shadow(0 0 5px ${color}55)"/>`
        );
      });

      // Last-point markers sit above every line and area.
      series.forEach((entry, seriesIndex) => {
        if (this.data.length === 0) return;
        const lastPoint = this.data[this.data.length - 1];
        if (!Array.isArray(lastPoint)) return;
        const slot = this.capacity - 1;
        const { x, y } = project(lastPoint[seriesIndex] || 0, slot);
        if (!compact) {
          layers.push(`<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="6.5" fill="${entry.color}" opacity="0.2"/>`);
        }
        layers.push(
          `<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="${compact ? 2.4 : 3.3}" ` +
            `fill="${entry.color}" stroke="#0b1230" stroke-width="1.8"/>`
        );
      });

      const grid = [];
      if (!compact) {
        const divisions = 4;
        for (let i = 0; i <= divisions; i += 1) {
          const value = (yMax * i) / divisions;
          const y = padT + plotH * (1 - i / divisions);
          grid.push(
            `<line x1="${padL}" y1="${y.toFixed(2)}" x2="${(padL + plotW).toFixed(2)}" y2="${y.toFixed(2)}" ` +
              `class="chart-grid-line${i === 0 ? ' solid' : ''}"/>`
          );
          const label = kind === 'percent' ? `${Math.round(value)}%` : formatRateAxis(value);
          grid.push(
            `<text x="${padL - 8}" y="${(y + 3.2).toFixed(2)}" text-anchor="end" class="chart-axis-label">${label}</text>`
          );
        }
      }

      const empty =
        this.data.length === 0 && !compact
          ? '<div class="chart-empty">Αναμονή δεδομένων…</div>'
          : '';

      this.container.innerHTML =
        `<svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" preserveAspectRatio="none" aria-hidden="true">` +
        `<defs>${defs.join('')}</defs>` +
        grid.join('') +
        layers.join('') +
        `</svg>${empty}`;
    }
  }

  window.PulseCharts = { LineChart };
})();
