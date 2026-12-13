// The diagrams on the overview: a flow, bars, a donut and columns built from the same records.
(() => {
  const { make, plural, share, hoverable, barChart, donutChart, colourFor } = Charts;
  const $ = id => document.getElementById(id);

  // [name, rows] pairs, biggest first.
  function groups(rows, key) {
    const found = new Map();
    rows.forEach(row => {
      const name = key(row) || 'Not specified';
      if (!found.has(name)) found.set(name, []);
      found.get(name).push(row);
    });
    return [...found].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
  }
  const stageOf = row => {
    const stage = String(row.status || '').trim().toLowerCase();
    return ['implemented', 'pilot', 'planned'].find(name => stage.includes(name)) || 'other';
  };
  const openDetail = (kind, value) => {
    window.location.href = `detail.html?${new URLSearchParams({ kind, value, source })}`;
  };

  function flow(all, rows) {
    const count = stage => rows.filter(row => stageOf(row) === stage).length;
    const steps = [
      [new Set(all.filter(row => row.is_master_company).map(row => row.company_name)).size, 'companies on the list'],
      [new Set(rows.map(row => row.company_name)).size, 'companies with AI initiatives'],
      [rows.length, 'AI initiatives'],
      [count('implemented'), 'implemented']
    ];
    const chain = make('div', 'flow');
    steps.forEach(([value, label], index) => {
      if (index) chain.append(make('span', 'flow-arrow', '→'));
      const step = make('div', 'flow-step');
      step.append(make('strong', '', value), make('span', '', label));
      chain.append(step);
    });
    $('flowDiagram').replaceChildren(chain,
      make('p', 'flow-note', `Also on the way: ${count('pilot')} pilot and ${count('planned')} planned.`));
  }

  function areas(rows) {
    $('areaDiagram').replaceChildren(barChart('Click an area to see its companies and initiatives.',
      groups(rows, row => row.initiative_group).map(([name, own]) => ({
        label: name,
        value: own.length,
        details: [`${plural(own.length, 'initiative', 'initiatives')} (${share(own.length, rows.length)}%)`,
          plural(new Set(own.map(row => row.company_name)).size, 'company', 'companies')],
        open: () => openDetail('initiative', name)
      }))));
  }

  // The donut swaps to the companies of a clicked industry, with a way back.
  function industries(rows) {
    const ranked = groups(rows, row => row.industry_group);
    const top = ranked.slice(0, ranked.length > 5 ? 4 : 5);
    const inUse = new Set();
    const showCompanies = (label, own) => () => {
      const chart = barChart(`${label}: top companies. Click one to open its initiatives.`,
        groups(own, row => row.company_name).slice(0, 6).map(([name, theirs]) => ({
          label: name,
          value: theirs.length,
          details: [plural(theirs.length, 'AI initiative', 'AI initiatives')],
          open: () => openDetail('company', name)
        })));
      const back = make('button', 'chart-chip chart-back', '← Back');
      back.type = 'button';
      back.addEventListener('click', () => industries(rows));
      chart.prepend(back);
      $('industryDiagram').replaceChildren(chart);
      back.focus({ preventScroll: true });
    };
    const slice = (label, own, colour) => ({
      label, colour, value: own.length,
      details: [`${plural(own.length, 'initiative', 'initiatives')} (${share(own.length, rows.length)}%)`, 'Click to see the companies'],
      open: showCompanies(label, own)
    });
    const slices = top.map(([name, own]) => slice(name, own, colourFor(name, inUse)));
    if (ranked.length > top.length) {
      slices.push(slice('Other industries', ranked.slice(top.length).flatMap(([, own]) => own), 'var(--series-other)'));
    }
    $('industryDiagram').replaceChildren(donutChart('Click a slice to see its companies.', slices, rows.length));
  }

  const SVG = 'http://www.w3.org/2000/svg';
  const svgElement = (tag, attributes, text) => {
    const element = document.createElementNS(SVG, tag);
    Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
    if (text !== undefined) element.textContent = text;
    return element;
  };
  const shortName = name => {
    const short = name.replace(/ (Ltd\.|Limited)$/, '');
    return short.length > 22 ? `${short.slice(0, 21)}…` : short;
  };

  // Companies with 4 or more initiatives on one graph: X is the company (with its initiative count),
  // Y is its average AI score.
  let lastRows = [];
  function companies(rows) {
    lastRows = rows;
    const list = groups(rows, row => row.company_name)
      .filter(([, own]) => own.length >= 4)
      .map(([name, own]) => {
        const scores = own.filter(row => row.merged_score !== null && row.merged_score !== '')
          .map(row => Number(row.merged_score)).filter(Number.isFinite);
        return {
          name,
          count: own.length,
          score: scores.length ? scores.reduce((sum, value) => sum + value, 0) / scores.length : null,
          implemented: own.filter(row => stageOf(row) === 'implemented').length
        };
      });
    const host = $('companyDiagram');
    if (!list.length) {
      host.replaceChildren(make('p', 'chart-note', 'No company has 4 or more AI initiatives in these records.'));
      return;
    }

    const width = Math.max(host.clientWidth || 900, list.length * 36 + 110);
    const left = 80;
    const top = 16;
    const base = 176;
    const step = (width - left - 10) / list.length;
    const x = index => left + step * (index + 0.5);
    const scored = list.filter(item => item.score !== null).map(item => item.score);
    const low = scored.length ? Math.max(0, Math.floor(Math.min(...scored) - 0.25)) : 0;
    const scoreY = score => base - (score - low) / (5 - low || 1) * (base - top - 12);

    const svg = svgElement('svg', { viewBox: `0 0 ${width} 340`, width, height: 340, class: 'combo' });
    for (let score = low; score <= 5; score += 0.5) {
      svg.append(
        svgElement('line', { x1: left, x2: width - 10, y1: scoreY(score), y2: scoreY(score), class: 'combo-grid' }),
        svgElement('text', { x: left - 8, y: scoreY(score) + 4, class: 'combo-tick' }, score.toFixed(1)));
    }
    svg.append(
      svgElement('line', { x1: left, x2: left, y1: top, y2: base, class: 'combo-axis' }),
      svgElement('line', { x1: left, x2: width - 10, y1: base, y2: base, class: 'combo-axis' }),
      svgElement('text', {
        x: 30, y: (top + base) / 2, transform: `rotate(-90 30 ${(top + base) / 2})`, class: 'combo-title'
      }, 'Average AI score'),
      svgElement('text', { x: (left + width) / 2, y: 334, class: 'combo-title' }, 'Company (number of AI initiatives)'));
    const points = list.map((item, index) => ({ item, index })).filter(point => point.item.score !== null);
    svg.append(svgElement('polyline', {
      points: points.map(point => `${x(point.index)},${scoreY(point.item.score)}`).join(' '), class: 'combo-line'
    }));
    points.forEach(({ item, index }) => svg.append(
      svgElement('circle', { cx: x(index), cy: scoreY(item.score), r: 5, class: 'combo-dot' }),
      svgElement('text', { x: x(index), y: scoreY(item.score) - 11, class: 'combo-value' }, item.score.toFixed(2))));

    list.forEach((item, index) => {
      svg.append(svgElement('text', {
        x: x(index), y: base + 14, transform: `rotate(-55 ${x(index)} ${base + 14})`, class: 'combo-name'
      }, `${shortName(item.name)} (${item.count})`));
      // One target per company, easier to hit than the dot.
      const hit = svgElement('rect', {
        x: left + step * index, y: top, width: step, height: base - top + 130, rx: 8, class: 'combo-hit', tabindex: 0, role: 'button'
      });
      hoverable(hit, {
        label: item.name,
        details: [`Average AI score: ${item.score === null ? 'not scored' : item.score.toFixed(2)}`,
          plural(item.count, 'AI initiative', 'AI initiatives'), `${item.implemented} implemented`, 'Click to open its initiatives'],
        open: () => openDetail('company', item.name)
      });
      hit.addEventListener('keydown', event => {
        if (event.key === 'Enter') openDetail('company', item.name);
      });
      svg.append(hit);
    });

    const scroller = make('div', 'combo-scroll');
    scroller.append(svg);
    host.replaceChildren(
      make('p', 'chart-note', `${list.length} companies, most initiatives first. Hover for details, click a company to open it.`),
      scroller);
  }
  let resizeTimer;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => companies(lastRows), 150);
  });

  function drawAll() {
    const rows = overviewRows.filter(row => String(row.merged_topic || '').trim());
    flow(overviewRows, rows);
    areas(rows);
    industries(rows);
    companies(rows);
  }
  // home.js announces each time it has loaded the numbers (first load and JEV/Qwen switch).
  // A fast reply can arrive before this script is listening, so also draw what is already there.
  document.addEventListener('overviewchanged', drawAll);
  if (overviewRows.length) drawAll();
})();
