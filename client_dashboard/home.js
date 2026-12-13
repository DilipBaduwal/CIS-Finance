const $ = id => document.getElementById(id);
let source = new URLSearchParams(location.search).get('source') === 'qwen' ? 'qwen' : 'jev';

// The rows behind the numbers, for the "?" charts.
let overviewRows = [];

function formatNumber(value) {
  return new Intl.NumberFormat().format(value);
}

function updateSourceLinks() {
  const query = `?source=${encodeURIComponent(source)}`;
  ['headerExplore', 'heroExplore', 'footerExplore'].forEach(id => {
    $(id).href = `initiatives.html${query}`;
  });
  document.querySelectorAll('.source').forEach(button => {
    button.classList.toggle('active', button.dataset.source === source);
    button.setAttribute('aria-pressed', String(button.dataset.source === source));
  });
}

function renderStats(metrics) {
  const stats = [
    { key: 'companies', label: 'COMPANIES', value: `${formatNumber(metrics.companyCount)} / ${formatNumber(metrics.totalCompanies)}`, note: 'companies with AI initiative records', primary: true },
    { key: 'initiatives', label: 'AI INITIATIVES', value: formatNumber(metrics.initiativeCount), note: 'recorded across the dataset' },
    { key: 'implemented', label: 'AI INITIATIVES IMPLEMENTED', value: `${formatNumber(metrics.stageCounts.implemented)} / ${formatNumber(metrics.initiativeCount)}`, note: 'recorded as implemented' },
    { key: 'pipeline', label: 'PILOT / PLANNED AI INITIATIVES', value: `${formatNumber(metrics.stageCounts.pilot)} / ${formatNumber(metrics.stageCounts.planned)}`, note: 'pilot / planned AI initiatives' }
  ];
  $('overviewStats').replaceChildren(...stats.map(stat => {
    const card = document.createElement('article');
    card.className = `stat-card${stat.primary ? ' stat-card-primary' : ''}`;
    const label = document.createElement('span');
    label.className = 'stat-label';
    label.textContent = stat.label;
    const value = document.createElement('strong');
    value.textContent = stat.value;
    const note = document.createElement('small');
    note.textContent = stat.note;
    // Hovering, tapping or pressing Enter on a card opens its explanation and charts.
    card.dataset.insight = stat.key;
    card.tabIndex = 0;
    card.setAttribute('role', 'button');
    card.setAttribute('aria-haspopup', 'dialog');
    card.append(label, value, note);
    return card;
  }));
}

function buildMetrics(rows) {
  const initiatives = rows.filter(row => String(row.merged_topic || '').trim());
  const companyCounts = new Map();
  const categories = new Map();
  const stageCounts = { implemented: 0, pilot: 0, planned: 0, other: 0 };

  initiatives.forEach(row => {
    const company = row.company_name || 'Company unavailable';
    companyCounts.set(company, (companyCounts.get(company) || 0) + 1);
    const category = row.initiative_group;
    categories.set(category, (categories.get(category) || 0) + 1);
    const stage = String(row.status || '').trim().toLowerCase();
    if (stage.includes('implemented')) stageCounts.implemented += 1;
    else if (stage.includes('pilot')) stageCounts.pilot += 1;
    else if (stage.includes('planned')) stageCounts.planned += 1;
    else stageCounts.other += 1;
  });

  const rankedCompanies = [...companyCounts.entries()]
    .map(([name, count]) => ({ name, count }))
    .sort((left, right) => right.count - left.count || left.name.localeCompare(right.name));
  const rankedCategories = [...categories.entries()]
    .map(([name, count]) => ({ name, count }))
    .sort((left, right) => right.count - left.count || left.name.localeCompare(right.name));

  return {
    companyCount: companyCounts.size,
    totalCompanies: new Set(rows.filter(row => row.is_master_company).map(row => row.company_name)).size,
    initiativeCount: initiatives.length,
    stageCounts,
    topCompany: rankedCompanies[0] || null,
    categories: rankedCategories
  };
}

async function loadOverview() {
  const status = $('overviewStatus');
  status.classList.remove('error');
  status.textContent = `Loading ${source.toUpperCase()} results…`;
  try {
    const query = new URLSearchParams({ source });
    const response = await fetch(`/api/data?${query}`);
    const result = await response.json();
    if (!response.ok || result.error) {
      throw new Error(result.error || `Overview request failed (${response.status})`);
    }
    overviewRows = result.rows || [];
    const metrics = buildMetrics(overviewRows);
    renderStats(metrics);
    document.dispatchEvent(new Event('overviewchanged'));
    status.textContent = response.headers.get('X-Dashboard-Cache') === 'stale'
      ? 'Showing saved results while Neon refreshes in the background.'
      : `${source.toUpperCase()} source · ${formatNumber(metrics.initiativeCount)} initiative records`;
  } catch (error) {
    status.textContent = `Unable to load the overview: ${error.message}`;
    status.classList.add('error');
    console.error('Unable to load the company intelligence overview', error);
  }
}

document.querySelectorAll('.source').forEach(button => {
  button.addEventListener('click', () => {
    source = button.dataset.source === 'qwen' ? 'qwen' : 'jev';
    updateSourceLinks();
    loadOverview();
  });
});

$('theme').addEventListener('click', () => document.body.classList.toggle('dark'));
updateSourceLinks();
loadOverview();
