let source = new URLSearchParams(location.search).get('source') === 'qwen' ? 'qwen' : 'jev';
let data = [];
let financialRange = null;
let searchQuery = '';
const sortState = {
  companies: { key: 'count', direction: 'desc' },
  initiatives: { key: 'count', direction: 'desc' }
};
const $ = id => document.getElementById(id);
const filterIds = ['industry', 'category', 'product'];
const categoricalFilters = ['industry', 'category', 'product'];
const categoricalKeys = {
  industry: 'bse_basic_industry_classification',
  category: 'industry_group',
  product: 'main_product_service_group'
};
const sourceRowsCache = new Map();
const sourceCacheStates = new Map();
let loadVersion = 0;
document.head.insertAdjacentHTML('beforeend', '<link rel="stylesheet" href="custom.css">');

function closeCustomMenus() {
  document.querySelectorAll('.custom-select.open').forEach(item => {
    item.classList.remove('open');
    item.querySelector('.custom-menu').style.display = 'none';
    item.querySelector('.custom-trigger').setAttribute('aria-expanded', 'false');
  });
}

document.addEventListener('click', event => {
  const trigger = event.target.closest('.custom-trigger');
  if (trigger) {
    const wrapper = trigger.closest('.custom-select');
    const wasOpen = wrapper.classList.contains('open');
    closeCustomMenus();
    if (!wasOpen) {
      wrapper.classList.add('open');
      wrapper.querySelector('.custom-menu').style.display = 'block';
      trigger.setAttribute('aria-expanded', 'true');
    }
    return;
  }
  if (!event.target.closest('.custom-select')) {
    closeCustomMenus();
  }
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape') closeCustomMenus();
});

function refreshCustom(id) {
  const select = $(id);
  const wrapper = select?.previousElementSibling;
  if (!select?.dataset.custom || !wrapper?.classList.contains('custom-select')) return;

  const trigger = wrapper.querySelector('.custom-trigger');
  const list = wrapper.querySelector('.custom-options');
  const icon = document.createElement('span');
  icon.textContent = '⌄';
  trigger.replaceChildren(document.createTextNode(select.options[select.selectedIndex]?.text || ''), icon);
  trigger.setAttribute('aria-expanded', wrapper.classList.contains('open'));
  list.replaceChildren();

  [...select.options].forEach(option => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = option.text;
    button.onclick = () => {
      select.value = option.value;
      select.dispatchEvent(new Event('change'));
      wrapper.classList.remove('open');
      wrapper.querySelector('.custom-menu').style.display = 'none';
      refreshCustom(id);
    };
    list.appendChild(button);
  });
}

function customFilters() {
  filterIds.forEach(id => {
    const select = $(id);
    if (!select) return;
    if (!select.dataset.custom) {
      select.dataset.custom = '1';
      const wrapper = document.createElement('div');
      wrapper.className = 'custom-select';
      wrapper.innerHTML = '<button class="custom-trigger" type="button" aria-haspopup="listbox"></button><div class="custom-menu"><input placeholder="Search…"><div class="custom-options"></div></div>';
      wrapper.querySelector('.custom-menu').style.display = 'none';
      select.parentNode.insertBefore(wrapper, select);
      select.style.display = 'none';
      wrapper.querySelector('input').oninput = event => {
        [...wrapper.querySelector('.custom-options').children].forEach(button => {
          button.hidden = !button.textContent.toLowerCase().includes(event.target.value.toLowerCase());
        });
      };
    }
    refreshCustom(id);
  });
}

function setDashboardStatus(message, { loading = false, error = false } = {}) {
  const status = $('dashboardStatus');
  status.textContent = message;
  if (loading) status.dataset.loading = 'true';
  else delete status.dataset.loading;
  status.classList.toggle('error', error);
}

async function getSourceRows(sourceName) {
  let rowsPromise = sourceRowsCache.get(sourceName);
  if (!rowsPromise) {
    const query = new URLSearchParams({ source: sourceName }).toString();
    rowsPromise = fetchRows(query);
    sourceRowsCache.set(sourceName, rowsPromise);
  }

  try {
    return await rowsPromise;
  } catch (error) {
    if (sourceRowsCache.get(sourceName) === rowsPromise) sourceRowsCache.delete(sourceName);
    throw error;
  }
}

function preloadSource(sourceName) {
  getSourceRows(sourceName).catch(error => {
    console.error(`Unable to preload ${sourceName} results`, error);
  });
}

function applyFilters(rows) {
  const categoricalRows = rows.filter(row => categoricalFilters.every(id => {
    const value = $(id).value;
    return !value || String(row[categoricalKeys[id]] || '') === value;
  }));
  const financialRows = financialRange ? categoricalRows.filter(row => {
    const rawValue = row[financialRange.key];
    const value = Number(rawValue);
    if (rawValue === null || rawValue === undefined || rawValue === '' || !Number.isFinite(value)) return false;
    return (financialRange.min === null || value >= financialRange.min) &&
      (financialRange.max === null || value <= financialRange.max);
  }) : categoricalRows;
  return { categoricalRows, filteredRows: financialRows };
}

function rowsForCategoricalFilter(rows, excludedFilter) {
  return rows.filter(row => categoricalFilters.every(id => {
    if (id === excludedFilter) return true;
    const value = $(id).value;
    return !value || String(row[categoricalKeys[id]] || '') === value;
  }));
}

function fill(id, key, rows) {
  const select = $(id);
  const oldValue = select.value;
  const values = [...new Set(rows.map(row => row[key]).filter(Boolean))].sort();
  select.replaceChildren(new Option(`All ${id}`, ''));
  values.forEach(value => select.add(new Option(value, value)));
  select.value = oldValue;
  refreshCustom(id);
}

async function fetchRows(query) {
  const sourceName = new URLSearchParams(query).get('source') || source;
  const response = await fetch('/api/data?' + query);
  const result = await response.json();
  if (!response.ok || result.error) throw new Error(result.error || `Dashboard request failed (${response.status})`);
  sourceCacheStates.set(sourceName, response.headers.get('X-Dashboard-Cache'));
  return result.rows || [];
}

async function load() {
  const version = ++loadVersion;
  const selectedSource = source;
  setDashboardStatus(`Loading ${selectedSource.toUpperCase()} results…`, { loading: true });
  let sourceRows;
  try {
    sourceRows = await getSourceRows(selectedSource);
  } catch (error) {
    if (version !== loadVersion) return;
    setDashboardStatus(`Unable to load ${selectedSource.toUpperCase()} results: ${error.message}`, { error: true });
    console.error(`Unable to load ${selectedSource} results`, error);
    return;
  }
  if (version !== loadVersion) return;

  categoricalFilters.forEach(id => {
    fill(id, categoricalKeys[id], rowsForCategoricalFilter(sourceRows, id));
  });
  const { filteredRows } = applyFilters(sourceRows);
  data = filteredRows;
  customFilters();
  render();
  setDashboardStatus(sourceCacheStates.get(selectedSource) === 'stale'
    ? 'Showing saved results; Neon is refreshing them for your next visit.'
    : '');
  preloadSource(selectedSource === 'jev' ? 'qwen' : 'jev');
}

function group(topic) {
  const text = (topic || '').toLowerCase();
  if (/clinical|trial|patient|diagnos|radiology|oncology|microscopy|screening|patholog|laboratory|hospital/.test(text)) return 'Clinical care & diagnostics';
  if (/drug|molecule|formulation|biologic|r&d|research|discovery|therapeutic/.test(text)) return 'Drug discovery & R&D';
  if (/manufactur|factory|process|quality|supply|inventory|demand/.test(text)) return 'Operations & manufacturing';
  if (/training|literacy|workforce|champion|capability/.test(text)) return 'AI capability & training';
  if (/governance|risk|compliance|policy|cybersecurity|security/.test(text)) return 'AI governance, risk & security';
  if (/platform|data|digital|integration|adoption|deployment|enablement|roadmap/.test(text)) return 'Digital AI adoption & platforms';
  return 'Other AI initiatives';
}

function averageScore(rows) {
  if (!rows.length) return '—';
  let total = 0;
  let hasScore = false;
  rows.forEach(row => {
    const rawScore = row.merged_score;
    const score = Number(rawScore);
    if (rawScore !== null && rawScore !== undefined && rawScore !== '' && Number.isFinite(score)) {
      total += score;
      hasScore = true;
    }
  });
  return hasScore ? (total / rows.length).toFixed(2) : '—';
}

function sortItems(items, list) {
  const { key, direction } = sortState[list];
  return items.sort((left, right) => {
    let comparison;
    if (key === 'name') {
      comparison = left.name.localeCompare(right.name, undefined, { sensitivity: 'base' });
    } else if (key === 'count') {
      comparison = left.rows.length - right.rows.length;
    } else {
      const leftScore = averageScore(left.rows);
      const rightScore = averageScore(right.rows);
      if (leftScore === '—') return rightScore === '—' ? left.name.localeCompare(right.name) : 1;
      if (rightScore === '—') return -1;
      comparison = Number(leftScore) - Number(rightScore);
    }
    if (comparison === 0) {
      return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' });
    }
    return direction === 'asc' ? comparison : -comparison;
  });
}

function render() {
  const companies = {};
  const topics = {};
  data.forEach(row => {
    const hasInitiative = row.merged_topic?.trim();
    if (row.is_master_company) {
      const company = companies[row.company_name] ??= { rows: [], industryGroup: row.industry_group };
      if (hasInitiative) company.rows.push(row);
    }
    if (hasInitiative) {
      (topics[group(row.merged_topic)] ??= []).push(row);
    }
  });
  const query = searchQuery.toLocaleLowerCase();
  const matchingGroups = Object.entries(topics).filter(([name]) =>
    query && name.toLocaleLowerCase().includes(query)
  );
  const matchingGroupNames = new Set(matchingGroups.map(([name]) => name));
  const matchingCompanyNames = new Set(Object.keys(companies)
    .filter(name => query && name.toLocaleLowerCase().includes(query)));
  const groupCompanyNames = new Set(matchingGroups.flatMap(([, rows]) =>
    rows.filter(row => row.is_master_company).map(row => row.company_name)
  ));
  const visibleCompanies = Object.entries(companies).filter(([name, company]) =>
    !query || matchingCompanyNames.has(name) || groupCompanyNames.has(name) ||
      company.rows.some(row => row.merged_topic?.toLocaleLowerCase().includes(query))
  );
  $('companyCount').textContent = visibleCompanies.length;
  const companyItems = visibleCompanies.map(([name, company]) => {
    const nameMatches = matchingCompanyNames.has(name);
    const matchingInitiatives = company.rows.filter(row => matchingGroupNames.size
      ? matchingGroupNames.has(group(row.merged_topic))
      : row.merged_topic?.toLocaleLowerCase().includes(query)
    );
    return {
      name,
      company,
      rows: query && !nameMatches ? matchingInitiatives : company.rows
    };
  });
  const companyCards = sortItems(companyItems, 'companies').map(({ name, company, rows: displayedRows }) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'row selectable-row dashboard-row';
    const details = document.createElement('div');
    const title = document.createElement('b');
    title.textContent = name;
    const subtitle = document.createElement('small');
    const nameMatches = matchingCompanyNames.has(name);
    const initiativeCount = displayedRows.length;
    subtitle.textContent = `${initiativeCount}${query && !nameMatches ? ' matching' : ''} initiatives · ${company.industryGroup || '—'}`;
    const count = document.createElement('span');
    count.className = 'score metric-cell';
    count.textContent = initiativeCount;
    const score = document.createElement('span');
    score.className = 'score metric-cell average-score';
    score.textContent = averageScore(displayedRows);
    details.append(title, subtitle);
    item.append(details, count, score);
    item.onclick = () => openDetail('company', name);
    return item;
  });
  if (!companyCards.length && query) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = `No companies match "${searchQuery}".`;
    companyCards.push(empty);
  }
  $('companies').replaceChildren(...companyCards);
  const visibleTopics = matchingGroups.length
    ? matchingGroups
    : query
    ? [...data.reduce((matches, row) => {
      if (!row.merged_topic?.trim()) return matches;
      const topicMatches = row.merged_topic.toLocaleLowerCase().includes(query);
      if (!topicMatches && !matchingCompanyNames.has(row.company_name)) return matches;
      if (!matches.has(row.merged_topic)) matches.set(row.merged_topic, []);
      matches.get(row.merged_topic).push(row);
      return matches;
    }, new Map())]
    : Object.entries(topics).sort((a, b) => b[1].length - a[1].length);
  $('initiativeCount').textContent = visibleTopics.length;
  const initiativeItems = visibleTopics.map(([name, rows]) => ({ name, rows }));
  const initiativeCards = sortItems(initiativeItems, 'initiatives').map(({ name, rows }) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'row selectable-row dashboard-row';
    const details = document.createElement('div');
    const title = document.createElement('b');
    title.textContent = name;
    const companyCount = new Set(rows.map(row => row.company_name)).size;
    const subtitle = document.createElement('small');
    subtitle.textContent = query && !matchingGroupNames.has(name)
      ? `${companyCount} ${companyCount === 1 ? 'company' : 'companies'} · ${rows.length} matching initiatives`
      : `${companyCount} companies · ${rows.length} source initiatives`;
    const count = document.createElement('span');
    count.className = 'score metric-cell';
    count.textContent = rows.length;
    const score = document.createElement('span');
    score.className = 'score metric-cell average-score';
    score.textContent = averageScore(rows);
    details.append(title, subtitle);
    item.append(details, count, score);
    item.onclick = () => {
      const matchingMasterCompanies = [...new Set(rows
        .filter(row => row.is_master_company)
        .map(row => row.company_name))];
      if (matchingMasterCompanies.length === 1) {
        openDetail('company', matchingMasterCompanies[0]);
      } else {
        openDetail('initiative', query ? group(name) : name);
      }
    };
    return item;
  });
  if (!initiativeCards.length && query) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = `No initiatives match "${searchQuery}".`;
    initiativeCards.push(empty);
  }
  $('initiatives').replaceChildren(...initiativeCards);
  document.querySelectorAll('.sort-arrow').forEach(button => {
    const current = sortState[button.dataset.list];
    const active = current.key === button.dataset.key;
    button.classList.toggle('active', active);
    button.textContent = active ? (current.direction === 'asc' ? '↑' : '↓') : '↕';
    button.setAttribute('aria-pressed', String(active));
    button.setAttribute('aria-label', `${button.title}; currently ${active ? current.direction + 'ending' : 'unsorted'}`);
  });
}

function searchDashboard() {
  searchQuery = $('company_search').value.trim();
  render();
}

function applyFinancialRange() {
  const minText = $('financial_min').value.trim();
  const maxText = $('financial_max').value.trim();
  const min = minText === '' ? null : Number(minText);
  const max = maxText === '' ? null : Number(maxText);
  if ((min !== null && (!Number.isFinite(min) || min < 0)) ||
      (max !== null && (!Number.isFinite(max) || max < 0)) ||
      (min !== null && max !== null && min > max)) {
    setDashboardStatus('Enter a valid financial range; the minimum must not exceed the maximum.', { error: true });
    return;
  }
  financialRange = min === null && max === null ? null : {
    key: $('financial_metric').value,
    min,
    max
  };
  load();
}

function openDetail(kind, value) {
  const query = new URLSearchParams({ kind, value, source });
  categoricalFilters.forEach(id => {
    if ($(id).value) query.set(id, $(id).value);
  });
  if (financialRange) {
    const numericParams = {
      l5y_total_income: ['income_min', 'income_max'],
      l5y_avg_income: ['avg_income_min', 'avg_income_max'],
      l5y_pbt: ['profit_min', 'profit_max'],
      l5y_avg_pbt: ['avg_profit_min', 'avg_profit_max']
    };
    const [minParam, maxParam] = numericParams[financialRange.key];
    if (financialRange.min !== null) query.set(minParam, String(financialRange.min));
    if (financialRange.max !== null) query.set(maxParam, String(financialRange.max));
  }
  window.location.href = `detail.html?${query}`;
}

categoricalFilters.forEach(id => $(id).addEventListener('change', load));
$('apply_financial_range').addEventListener('click', applyFinancialRange);
$('company_search').addEventListener('input', searchDashboard);
document.querySelectorAll('.sort-arrow').forEach(button => {
  button.addEventListener('click', () => {
    const current = sortState[button.dataset.list];
    sortState[button.dataset.list] = {
      key: button.dataset.key,
      direction: current.key === button.dataset.key
        ? (current.direction === 'asc' ? 'desc' : 'asc')
        : 'asc'
    };
    render();
  });
});
document.querySelectorAll('.source').forEach(button => {
  button.classList.toggle('active', button.dataset.source === source);
  button.onclick = () => {
    document.querySelectorAll('.source').forEach(item => item.classList.remove('active'));
    button.classList.add('active');
    source = button.dataset.source;
    const overviewLink = document.querySelector('.header-link');
    if (overviewLink) overviewLink.href = source === 'qwen' ? '/?source=qwen' : '/';
    load();
  };
});
const overviewLink = document.querySelector('.header-link');
if (overviewLink) overviewLink.href = source === 'qwen' ? '/?source=qwen' : '/';
$('clear').onclick = () => {
  filterIds.forEach(id => { $(id).value = ''; });
  $('financial_metric').value = 'l5y_total_income';
  $('financial_min').value = '';
  $('financial_max').value = '';
  financialRange = null;
  $('company_search').value = '';
  searchQuery = '';
  customFilters();
  load();
};
$('theme').onclick = () => document.body.classList.toggle('dark');
load();
