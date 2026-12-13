// Hover over an overview number for a short explanation and charts you can click through.
(() => {
  const { make, plural, share, hideTip, barChart, donutChart, colourFor } = Charts;
  const modal = document.getElementById('insights');
  const body = document.getElementById('insightsBody');

  let card = 'companies';
  let view = 0;
  let drill = null; // { label, test } for the rows whose companies are listed
  let showAll = false;

  const stageOf = row => {
    const stage = String(row.status || '').trim().toLowerCase();
    return ['implemented', 'pilot', 'planned'].find(name => stage.includes(name)) || 'other';
  };
  const stages = [
    ['implemented', 'In operation', 'var(--series-1)'],
    ['pilot', 'Pilot', 'var(--series-2)'],
    ['planned', 'Planned', 'var(--series-3)'],
    ['other', 'Not specified', 'var(--series-other)']
  ];
  const companiesIn = rows => new Set(rows.map(row => row.company_name)).size;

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

  // "picked" carries the area and stage that were clicked, so the details page shows only those.
  function openCompany(value, picked = {}) {
    window.location.href = `detail.html?${new URLSearchParams({ kind: 'company', value, source, ...picked })}`;
  }

  function chip(text, pressed, onClick) {
    const element = make('button', 'chart-chip', text);
    element.type = 'button';
    element.setAttribute('aria-pressed', String(pressed));
    element.addEventListener('click', () => {
      hideTip();
      onClick();
      draw();
    });
    return element;
  }

  const show = (label, test, picked) => () => {
    drill = { label, test, picked };
    showAll = false;
    draw();
    body.querySelector('.chart-back')?.focus({ preventScroll: true });
  };

  function companyBars(label, rows, picked) {
    const list = groups(rows, row => row.company_name);
    const chart = barChart(`${label}: ${plural(list.length, 'company', 'companies')}. Click one to open its initiatives.`,
      (showAll ? list : list.slice(0, 10)).map(([name, own]) => ({
        label: name,
        value: own.length,
        details: [plural(own.length, 'AI initiative', 'AI initiatives'),
          `${own.filter(row => stageOf(row) === 'implemented').length} in operation`, 'Click to open its initiatives'],
        open: () => openCompany(name, picked)
      })));
    if (list.length > 10) {
      chart.append(chip(showAll ? 'Show top 10 only' : `Show all ${list.length}`, false, () => { showAll = !showAll; }));
    }
    return chart;
  }

  // Bars by area (or industry) for the rows that pass the test.
  function groupBars(note, rows, key, test, detail, picked) {
    return barChart(note, groups(rows.filter(test), key).map(([name, own]) => ({
      label: name,
      value: own.length,
      details: detail(name, own),
      open: show(name, row => test(row) && (key(row) || 'Not specified') === name, { ...picked, area: name })
    })));
  }

  function stageDonut(note, rows, keys) {
    const chosen = rows.filter(row => keys.includes(stageOf(row)));
    const slices = stages.filter(([key]) => keys.includes(key)).map(([key, label, colour]) => {
      const own = chosen.filter(row => stageOf(row) === key);
      return {
        label, colour, value: own.length,
        details: [`${plural(own.length, 'initiative', 'initiatives')} (${share(own.length, chosen.length)}%)`,
          plural(companiesIn(own), 'company', 'companies'), 'Click to see the companies'],
        open: show(label, row => stageOf(row) === key, { stage: key })
      };
    }).filter(slice => slice.value);
    return donutChart(note, slices, chosen.length);
  }

  const area = row => row.initiative_group;
  const areaDetail = (all, what) => (name, own) => [
    `${own.length} of ${all.filter(row => area(row) === name).length} initiatives in this area ${what}`,
    plural(companiesIn(own), 'company', 'companies'),
    'Click to see the companies'
  ];

  // What each "?" shows: a title, a little information and its charts.
  const cards = {
    companies(rows, all) {
      const listed = new Set(all.filter(row => row.is_master_company).map(row => row.company_name));
      const withAi = companiesIn(rows);
      const outside = [...new Set(rows.filter(row => !listed.has(row.company_name)).map(row => row.company_name))];
      const industry = row => row.industry_group;
      return {
        title: 'Companies',
        info: `${withAi} is the number of companies with at least one AI initiative in the records; ${listed.size} is the number of companies on the list.`
          + (outside.length ? ` The ${withAi} includes ${outside.join(', ')}, which is not on that list.` : ''),
        views: [
          ['Coverage', () => donutChart('Click "With AI initiatives" to see the companies.', [
            { label: 'With AI initiatives', value: withAi, colour: 'var(--series-1)',
              details: [plural(withAi, 'company', 'companies'), 'Click to see them'], open: show('With AI initiatives', () => true) },
            { label: 'None in the records', value: Math.max(listed.size - withAi, 0), colour: 'var(--series-other)',
              details: [`No AI initiative found in the reports we hold`] }
          ], Math.max(listed.size, withAi), 'companies')],
          ['By industry', () => barChart('Companies with AI initiatives, by industry. Click one to see them.',
            groups(rows, industry).map(([name, own]) => ({ name, own, count: companiesIn(own) }))
              .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
              .map(({ name, own, count }) => ({
                label: name, value: count,
                details: [plural(count, 'company', 'companies'), plural(own.length, 'AI initiative', 'AI initiatives'), 'Click to see them'],
                open: show(name, row => (industry(row) || 'Not specified') === name)
              })))]
        ]
      };
    },
    initiatives(rows) {
      return {
        title: 'AI initiatives',
        info: `${rows.length} AI projects or uses of AI described by ${companiesIn(rows)} companies. They are grouped into areas by their descriptions.`,
        views: [
          ['Share', () => {
            const areas = groups(rows, area);
            const top = areas.slice(0, areas.length > 5 ? 4 : 5);
            const inUse = new Set();
            const slice = (label, own, colour) => {
              const members = new Set(own);
              return { label, colour, value: own.length,
                details: [`${plural(own.length, 'initiative', 'initiatives')} (${share(own.length, rows.length)}%)`, 'Click to see the companies'],
                open: show(label, row => members.has(row), { area: [...new Set(own.map(area))].join('|') }) };
            };
            const slices = top.map(([name, own]) => slice(name, own, colourFor(name, inUse)));
            if (areas.length > top.length) {
              slices.push(slice('Other areas', areas.slice(top.length).flatMap(([, own]) => own), 'var(--series-other)'));
            }
            return donutChart('Share of AI initiatives by area. Click a slice to see its companies.', slices, rows.length);
          }],
          ['By area', () => groupBars('AI initiatives per area. Click one to see its companies.', rows, area, () => true,
            (name, own) => [`${plural(own.length, 'initiative', 'initiatives')} (${share(own.length, rows.length)}%)`,
              plural(companiesIn(own), 'company', 'companies'), 'Click to see the companies'])]
        ]
      };
    },
    implemented(rows) {
      const test = row => stageOf(row) === 'implemented';
      const count = rows.filter(test).length;
      return {
        title: 'AI initiatives implemented',
        info: `${count} of the ${rows.length} initiatives (${share(count, rows.length)}%) are reported as implemented, meaning already in use.`,
        views: [
          ['All stages', () => stageDonut('Where all initiatives stand. Click a slice to see the companies.', rows, stages.map(([key]) => key))],
          ['By area', () => groupBars('Implemented initiatives per area. Click one to see its companies.', rows, area, test, areaDetail(rows, 'are implemented'), { stage: 'implemented' })],
          ['Companies', () => companyBars('Implemented', rows.filter(test), { stage: 'implemented' })]
        ]
      };
    },
    pipeline(rows) {
      const test = row => ['pilot', 'planned'].includes(stageOf(row));
      const count = stage => rows.filter(row => stageOf(row) === stage).length;
      return {
        title: 'Pilot / planned AI initiatives',
        info: `${count('pilot')} initiatives are pilots (being tried on a small scale) and ${count('planned')} are planned (announced for later). These are what may come into use next.`,
        views: [
          ['Pilot vs planned', () => stageDonut('Click a slice to see the companies.', rows, ['pilot', 'planned'])],
          ['By area', () => groupBars('Pilot and planned initiatives per area. Click one to see its companies.', rows, area, test, areaDetail(rows, 'are pilot or planned'), { stage: 'pilot|planned' })],
          ['Companies', () => companyBars('Pilot or planned', rows.filter(test), { stage: 'pilot|planned' })]
        ]
      };
    }
  };

  function draw() {
    hideTip();
    const rows = overviewRows.filter(row => String(row.merged_topic || '').trim());
    const { title, info, views } = cards[card](rows, overviewRows);
    document.getElementById('insightsTitle').textContent = title;
    document.getElementById('insightsScope').textContent = `${source.toUpperCase()} results · click inside to keep this open`;

    const tabs = make('div', 'chart-tabs');
    views.forEach(([label], index) => tabs.append(chip(label, view === index && !drill, () => {
      view = index;
      drill = null;
      showAll = false;
    })));
    let chart;
    if (drill) {
      chart = companyBars(drill.label, rows.filter(drill.test), drill.picked);
      const back = chip('← Back', false, () => {
        drill = null;
        showAll = false;
      });
      back.classList.add('chart-back');
      chart.prepend(back);
    } else {
      chart = views[view][1]();
    }
    body.replaceChildren(make('p', 'insights-info', info), tabs, chart);
  }

  const button = () => document.querySelector(`[data-insight="${card}"]`);
  const panel = Charts.floatingWindow(modal, button);
  // Hovering opens the window and leaving closes it. A click keeps it open until ×, Esc or a click elsewhere.
  let pinned = false;
  let openTimer;
  let closeTimer;
  const stats = document.getElementById('overviewStats');
  const cardAt = element => element.closest?.('[data-insight]');

  function openCard(key) {
    card = key;
    view = 0;
    drill = null;
    showAll = false;
    panel.openOnHover(draw);
  }
  const closeSoon = () => {
    clearTimeout(closeTimer);
    if (!pinned) closeTimer = setTimeout(() => panel.close(false), 300);
  };
  const keep = () => clearTimeout(closeTimer);

  stats.addEventListener('pointerover', event => {
    const over = cardAt(event.target);
    if (event.pointerType !== 'mouse' || !over || over.contains(event.relatedTarget)) return;
    keep();
    if (panel.isOpen() && (pinned || over.dataset.insight === card)) return;
    clearTimeout(openTimer);
    openTimer = setTimeout(() => {
      pinned = false;
      openCard(over.dataset.insight);
    }, 150);
  });
  stats.addEventListener('pointerout', event => {
    const left = cardAt(event.target);
    if (event.pointerType !== 'mouse' || !left || left.contains(event.relatedTarget)) return;
    clearTimeout(openTimer);
    closeSoon();
  });
  modal.addEventListener('pointerenter', keep);
  modal.addEventListener('pointerleave', event => {
    if (event.pointerType === 'mouse') closeSoon();
  });
  modal.addEventListener('pointerdown', () => { pinned = true; keep(); });

  function pin(key) {
    clearTimeout(openTimer);
    keep();
    if (!panel.isOpen() || key !== card) openCard(key);
    pinned = true;
  }
  stats.addEventListener('click', event => {
    const clicked = cardAt(event.target);
    if (clicked) pin(clicked.dataset.insight);
  });
  stats.addEventListener('keydown', event => {
    const focused = cardAt(event.target);
    if (!focused || !['Enter', ' '].includes(event.key)) return;
    event.preventDefault();
    pin(focused.dataset.insight);
    modal.querySelector('.insights-bar button').focus({ preventScroll: true });
  });
  // The path is taken before a chart redraws, so clicks on replaced bars still count as inside.
  document.addEventListener('click', event => {
    const inside = event.composedPath().some(element => element === modal || element === stats);
    if (!inside && panel.isOpen()) panel.close(false);
  });
  // Switching between JEV and Qwen reloads the numbers.
  document.addEventListener('overviewchanged', () => {
    if (panel.isOpen()) draw();
  });
})();
