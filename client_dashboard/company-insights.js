// "Chart" buttons on the two lists: takeaways and charts for whatever that list shows now.
(() => {
  const modal = document.getElementById('insights');
  const body = document.getElementById('insightsBody');
  let opener = document.getElementById('openInsights');
  let mode = 'companies'; // which list the window describes: 'companies' or 'initiatives'

  const { make, plural, share, hideTip, barChart, donutChart, columnChart, colourFor } = Charts;

  let view = 'companies';
  let drill = null; // the bar, slice or column that was clicked
  let showAll = false;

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

  const stageOf = row => {
    const stage = String(row.status || '').trim().toLowerCase();
    return ['implemented', 'pilot', 'planned'].includes(stage) ? stage : 'other';
  };
  function companyDetails(item, total) {
    const live = item.rows.filter(row => String(row.status).trim().toLowerCase() === 'implemented').length;
    return [
      `${plural(item.count, 'initiative', 'initiatives')} (${share(item.count, total)}% of all)`,
      `${live} in operation`,
      `Average AI score: ${averageScore(item.rows)}`,
      item.industry,
      'Click to open its initiatives'
    ];
  }

  const tileRow = values => {
    const tiles = make('div', 'tiles');
    values.forEach(([value, label]) => {
      const tile = make('div');
      tile.append(make('strong', '', value), make('span', '', label));
      tiles.append(tile);
    });
    return tiles;
  };
  const tabRow = options => {
    const tabs = make('div', 'chart-tabs');
    options.forEach(([key, label]) => {
      tabs.append(chip(label, view === key, () => {
        view = key;
        drill = null;
        showAll = false;
      }));
    });
    return tabs;
  };
  const drillInto = next => () => {
    drill = next;
    showAll = false;
    draw();
    body.querySelector('.chart-back')?.focus({ preventScroll: true });
  };
  const withBack = chart => {
    const back = chip('← Back', false, () => {
      drill = null;
      showAll = false;
    });
    back.classList.add('chart-back');
    chart.prepend(back);
    return chart;
  };
  const companiesIn = rows => new Set(rows.map(row => row.company_name)).size;

  // The companies behind a set of initiative rows, most initiatives first.
  function companyBars(label, rows, picked) {
    const groups = new Map();
    rows.forEach(row => {
      if (!groups.has(row.company_name)) groups.set(row.company_name, []);
      groups.get(row.company_name).push(row);
    });
    const list = [...groups].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
    const chart = barChart(`${label}: ${plural(list.length, 'company', 'companies')}. Click one to open its initiatives.`,
      (showAll ? list : list.slice(0, 10)).map(([name, own]) => ({
        label: name,
        value: own.length,
        details: [`${plural(own.length, 'initiative', 'initiatives')} here`,
          `Average AI score: ${averageScore(own)}`, 'Click to open its initiatives'],
        open: () => openDetail('company', name, picked)
      })));
    if (list.length > 10) {
      chart.append(chip(showAll ? 'Show top 10 only' : `Show all ${list.length}`, false, () => { showAll = !showAll; }));
    }
    return chart;
  }

  function drawInitiatives() {
    const areas = visibleInitiativeItems
      .map(item => ({ name: item.name, rows: item.rows, count: item.rows.length }))
      .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    const rows = areas.flatMap(area => area.rows);
    const total = rows.length;
    document.getElementById('insightsScope').textContent =
      `${source.toUpperCase()} results · ${plural(areas.length, 'initiative area', 'initiative areas')} in the current list`;
    if (!total) {
      body.replaceChildren(make('p', 'empty-state', 'No AI initiatives to chart for this selection.'));
      return;
    }
    const tiles = tileRow([
      [total, 'AI initiatives'],
      [companiesIn(rows), 'companies behind them'],
      [`${share(rows.filter(row => stageOf(row) === 'implemented').length, total)}%`, 'in operation'],
      [`${share(areas[0].count, total)}%`, `in ${areas[0].name}`]
    ]);
    const tabs = tabRow([['areas', 'Areas'], ['share', 'Share'], ['stages', 'Stages'], ['scores', 'Scores']]);
    // Opens the companies behind the rows that pass the test, and keeps following the filters.
    const companiesWhere = (label, test, picked) => drillInto({ label, test, picked });
    const areaDetails = area => [
      `${plural(area.count, 'initiative', 'initiatives')} (${share(area.count, total)}%)`,
      `${plural(companiesIn(area.rows), 'company', 'companies')}`,
      `Average AI score: ${averageScore(area.rows)}`,
      'Click to see the companies'
    ];

    let chart;
    if (drill) {
      chart = withBack(companyBars(drill.label, rows.filter(drill.test), drill.picked));
    } else if (view === 'share') {
      const top = areas.slice(0, areas.length > 5 ? 4 : 5);
      const inUse = new Set();
      const slice = (label, members, colour) => {
        const own = new Set(members.flatMap(area => area.rows));
        return {
          label, colour, value: own.size,
          details: [`${plural(own.size, 'initiative', 'initiatives')} (${share(own.size, total)}%)`,
            `${plural(companiesIn([...own]), 'company', 'companies')}`, 'Click to see the companies'],
          open: companiesWhere(label, row => own.has(row), { area: members.map(area => area.name).join('|') })
        };
      };
      const slices = top.map(area => slice(area.name, [area], colourFor(area.name, inUse)));
      if (areas.length > top.length) slices.push(slice('Other areas', areas.slice(top.length), 'var(--series-other)'));
      chart = donutChart('Share of AI initiatives by area. Click a slice to see its companies.', slices, total);
    } else if (view === 'stages') {
      const slices = [
        ['implemented', 'In operation', 'var(--series-1)'],
        ['pilot', 'Pilot', 'var(--series-2)'],
        ['planned', 'Planned', 'var(--series-3)'],
        ['other', 'Not specified', 'var(--series-other)']
      ].map(([stage, label, colour]) => {
        const own = rows.filter(row => stageOf(row) === stage);
        return {
          label, colour, value: own.length,
          details: [`${plural(own.length, 'initiative', 'initiatives')} (${share(own.length, total)}%)`,
            `${plural(companiesIn(own), 'company', 'companies')}`, 'Click to see the companies'],
          open: companiesWhere(label, row => stageOf(row) === stage, { stage })
        };
      }).filter(slice => slice.value);
      chart = donutChart('How far the AI initiatives have got. Click a slice to see the companies.', slices, total);
    } else if (view === 'scores') {
      chart = columnChart('Number of initiatives at each AI score. Click a column to see the companies.',
        [1, 2, 3, 4, 5].map(score => {
          const test = row => Math.round(Number(row.merged_score)) === score;
          const value = rows.filter(test).length;
          return {
            label: `AI score ${score}`,
            short: String(score),
            value,
            details: [`${plural(value, 'initiative', 'initiatives')} (${share(value, total)}%)`],
            open: value ? companiesWhere(`AI score ${score}`, test, { score }) : () => {}
          };
        }), 'AI score out of 5');
    } else {
      chart = barChart('AI initiatives per area. Click one to see its companies.', areas.map(area => ({
        label: area.name,
        value: area.count,
        details: areaDetails(area),
        open: () => {
          const name = area.name;
          // Rows are matched to the area again on each redraw.
          drillInto({ label: name, picked: { area: name }, test: row => visibleInitiativeItems.some(item => item.name === name && item.rows.includes(row)) })();
        }
      })));
    }
    body.replaceChildren(tiles, tabs, chart);
  }

  function draw() {
    hideTip();
    document.getElementById('insightsTitle').textContent =
      mode === 'initiatives' ? 'Initiative insights' : 'Company AI insights';
    if (mode === 'initiatives') return drawInitiatives();
    const companies = visibleCompanyItems.map(item => ({
      name: item.name,
      rows: item.rows,
      count: item.rows.length,
      industry: item.company.industryGroup || 'Not specified'
    })).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    const active = companies.filter(item => item.count);
    const total = active.reduce((sum, item) => sum + item.count, 0);
    document.getElementById('insightsScope').textContent =
      `${source.toUpperCase()} results · ${plural(companies.length, 'company', 'companies')} in the current list`;
    if (!total) {
      body.replaceChildren(make('p', 'empty-state', 'No AI initiatives to chart for this selection.'));
      return;
    }

    const industries = new Map();
    active.forEach(item => industries.set(item.industry, (industries.get(item.industry) || 0) + item.count));
    const ranked = [...industries].sort((a, b) => b[1] - a[1]);

    const tiles = tileRow([
      [`${active.length} / ${companies.length}`, 'companies report AI'],
      [total, 'AI initiatives'],
      [`${share(active.slice(0, 5).reduce((sum, item) => sum + item.count, 0), total)}%`, 'held by the top 5 companies'],
      [`${share(ranked[0][1], total)}%`, `in ${ranked[0][0]}`]
    ]);
    const tabs = tabRow([['companies', 'Companies'], ['industry', 'Industries'], ['stages', 'Stages'], ['spread', 'AI spread']]);

    const companyChart = (list, note) => {
      const shown = showAll ? list : list.slice(0, 10);
      const chart = barChart(note, shown.map(item => ({
        label: item.name,
        value: item.value ?? item.count,
        details: companyDetails(item, total),
        open: () => openDetail('company', item.name, drill?.picked)
      })));
      if (list.length > 10) {
        chart.append(chip(showAll ? 'Show top 10 only' : `Show all ${list.length}`, false, () => { showAll = !showAll; }));
      }
      return chart;
    };
    let chart;
    if (drill) {
      const list = companies
        .map(item => ({ ...item, value: drill.value(item) }))
        .filter(drill.test || (item => item.value))
        .sort((x, y) => y.value - x.value || x.name.localeCompare(y.name));
      chart = companyChart(list, `${drill.label}: ${plural(list.length, 'company', 'companies')}. Click one to open its initiatives.`);
      withBack(chart);
    } else if (view === 'companies') {
      chart = companyChart(active, 'AI initiatives per company. Hover for details, click to open.');
    } else if (view === 'industry') {
      const top = ranked.slice(0, ranked.length > 5 ? 4 : 5).map(([name]) => name);
      const inUse = new Set();
      const slice = (label, has, colour) => {
        const members = active.filter(item => has(item.industry));
        const value = members.reduce((sum, item) => sum + item.count, 0);
        return {
          label, value, colour,
          details: [
            `${plural(value, 'initiative', 'initiatives')} (${share(value, total)}%)`,
            `${plural(members.length, 'company', 'companies')} reporting AI`,
            `Most active: ${members[0].name}`
          ],
          open: drillInto({ label, value: item => has(item.industry) ? item.count : 0 })
        };
      };
      const slices = top.map(name => slice(name, industry => industry === name, colourFor(name, inUse)));
      if (ranked.length > top.length) {
        slices.push(slice('Other industries', industry => !top.includes(industry), 'var(--series-other)'));
      }
      chart = donutChart('Share of AI initiatives by industry. Click a slice to see its companies.', slices, total);
    } else if (view === 'stages') {
      const slices = [
        ['implemented', 'In operation', 'var(--series-1)'],
        ['pilot', 'Pilot', 'var(--series-2)'],
        ['planned', 'Planned', 'var(--series-3)'],
        ['other', 'Not specified', 'var(--series-other)']
      ].map(([stage, label, colour]) => {
        const inStage = item => item.rows.filter(row => stageOf(row) === stage).length;
        const value = active.reduce((sum, item) => sum + inStage(item), 0);
        return {
          label, value, colour,
          details: [`${plural(value, 'initiative', 'initiatives')} (${share(value, total)}%)`,
            `${plural(active.filter(inStage).length, 'company', 'companies')}`],
          open: drillInto({ label, value: inStage, picked: { stage } })
        };
      }).filter(slice => slice.value);
      chart = donutChart('How far the AI initiatives have got. Click a slice to see the companies.', slices, total);
    } else {
      const buckets = [['0', 0, 0], ['1', 1, 1], ['2–3', 2, 3], ['4–6', 4, 6], ['7+', 7, Infinity]];
      chart = columnChart('Number of companies. Click a column to see them.',
        buckets.map(([range, low, high]) => {
          const test = item => item.count >= low && item.count <= high;
          const value = companies.filter(test).length;
          const label = `${range} ${range === '1' ? 'initiative' : 'initiatives'}`;
          return {
            label,
            short: range,
            value,
            details: [`${plural(value, 'company', 'companies')} (${share(value, companies.length)}% of the list)`],
            open: value ? drillInto({ label, value: item => item.count, test }) : () => {}
          };
        }), 'AI initiatives per company');
    }
    body.replaceChildren(tiles, tabs, chart);
  }

  const panel = Charts.floatingWindow(modal, () => opener);
  // Which list each Chart button describes, and the tab it starts on.
  const lists = { openInsights: ['companies', 'companies'], openInitiativeInsights: ['initiatives', 'areas'] };
  Charts.hoverTriggers({
    panel,
    modal,
    selector: '.chart-button',
    keyOf: button => lists[button.id][0],
    current: () => mode,
    show: list => {
      const [id, [, firstView]] = Object.entries(lists).find(([, value]) => value[0] === list);
      if (mode !== list) {
        mode = list;
        view = firstView;
        drill = null;
        showAll = false;
      }
      opener = document.getElementById(id);
      panel.openOnHover(draw);
    }
  });
  // The page stays usable behind the window, so follow search and filter changes.
  document.addEventListener('listschanged', () => {
    if (panel.isOpen()) draw();
  });
})();
