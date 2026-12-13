const $ = id => document.getElementById(id);
const originalParams = new URLSearchParams(location.search);
const embeddedQuery = originalParams.get('kind') || '';
const params = !originalParams.has('value') && embeddedQuery.includes('&value=')
  ? new URLSearchParams(`kind=${embeddedQuery}`)
  : originalParams;
const kind = params.get('kind');
const value = params.get('value') || '';
const source = params.get('source') === 'qwen' ? 'qwen' : 'jev';
$('backLink').href = `initiatives.html?source=${source}`;
let allRows = [];
// What was picked in a chart before opening this page: area, stage and/or score ("|" separates choices).
const CROSS_KEYS = ['area', 'stage', 'score'];
const STAGE_NAMES = { implemented: 'In operation', pilot: 'Pilot', planned: 'Planned', other: 'Stage not specified' };
const cross = Object.fromEntries(CROSS_KEYS.filter(key => params.get(key)).map(key => [key, params.get(key).split('|')]));
const stageOf = row => {
  const stage = String(row.status || '').trim().toLowerCase();
  return ['implemented', 'pilot', 'planned'].find(name => stage.includes(name)) || 'other';
};
const matchesCross = row =>
  (!cross.area || cross.area.includes(row.initiative_group) || cross.area.includes(row.merged_topic)) &&
  (!cross.stage || cross.stage.includes(stageOf(row))) &&
  (!cross.score || cross.score.includes(String(Math.round(Number(row.merged_score)))));

function showCross(total) {
  if (!Object.keys(cross).length) return;
  const picked = [
    ...(cross.area || []),
    ...(cross.stage || []).map(stage => STAGE_NAMES[stage] || stage),
    ...(cross.score || []).map(score => `AI score ${score}`)
  ];
  const all = new URLSearchParams(params);
  CROSS_KEYS.forEach(key => all.delete(key));
  const link = document.createElement('a');
  link.href = `detail.html?${all}`;
  link.textContent = `Show all ${total} initiatives`;
  $('crossNote').replaceChildren(`Showing only: ${picked.join(' · ')}`, link);
  $('crossNote').classList.remove('hidden');
}
let detailSort = { key: null, direction: 'asc' };

function setLoading(element, message, loading) {
  element.textContent = message;
  if (loading) element.dataset.loading = 'true';
  else delete element.dataset.loading;
}

function addCell(row, value, className = '') {
  const cell = document.createElement('td');
  if (className) cell.className = className;
  cell.textContent = value === null || value === undefined || value === '' ? '—' : value;
  row.appendChild(cell);
  return cell;
}

async function openEvidence(row, button) {
  button.disabled = true;
  $('evidenceTitle').textContent = row.merged_topic || 'Unassigned initiative';
  $('evidenceMeta').textContent = `${row.company_name || 'Company unavailable'} · Score ${row.merged_score ?? '—'} · ${row.status || 'Stage unavailable'}`;
  $('aiExplanation').textContent = row.ai_explanation || '';
  $('aiExplanationWrap').classList.toggle('hidden', !row.ai_explanation);
  $('evidenceChunk').textContent = '';
  $('evidenceRationale').textContent = '';
  $('evidenceRationaleWrap').classList.add('hidden');
  $('evidenceError').textContent = '';
  $('evidenceError').classList.add('hidden');
  const loadingStatus = $('evidenceLoadingStatus');
  setLoading(loadingStatus, 'Loading original source chunk…', true);
  loadingStatus.classList.remove('hidden');
  $('evidenceModal').classList.remove('hidden');
  $('closeEvidence').focus();

  try {
    const query = new URLSearchParams({
      source,
      company: row.source_company,
      topic: row.merged_topic
    });
    const response = await fetch(`/api/evidence?${query}`);
    const result = await response.json();
    if (!response.ok || result.error) {
      throw new Error(result.error || `Evidence request failed (${response.status})`);
    }

    const evidence = result.evidence;
    $('evidenceMeta').textContent = `${row.company_name || 'Company unavailable'} · Score ${row.merged_score ?? '—'} · ${row.status || 'Stage unavailable'}${evidence.page_ranges ? ` · Pages ${evidence.page_ranges}` : ''}`;
    $('evidenceChunk').textContent = evidence.original_chunk_text || 'No original source chunk is available for this initiative.';
    $('evidenceRationale').textContent = evidence.merge_rationale || '';
    $('evidenceRationaleWrap').classList.toggle('hidden', !evidence.merge_rationale);
  } catch (error) {
    console.error('Unable to load source evidence', error);
    $('evidenceChunk').textContent = 'The source chunk could not be loaded.';
    $('evidenceError').textContent = error.message;
    $('evidenceError').classList.remove('hidden');
  } finally {
    loadingStatus.classList.add('hidden');
    delete loadingStatus.dataset.loading;
    button.disabled = !row.has_source_chunk;
  }
}

function populateFilters(rows) {
  const scoreFilter = $('scoreFilter');
  const stageFilter = $('stageFilter');
  const scores = [...new Set(rows
    .map(row => row.merged_score)
    .filter(score => score !== null && score !== undefined && score !== ''))]
    .sort((left, right) => Number(left) - Number(right));
  const stages = [...new Set(rows
    .map(row => String(row.status || '').trim())
    .filter(Boolean))]
    .sort((left, right) => left.localeCompare(right));

  scoreFilter.replaceChildren(new Option('All scores', ''), ...scores.map(score => new Option(String(score), String(score))));
  stageFilter.replaceChildren(new Option('All stages', ''), ...stages.map(stage => new Option(stage, stage)));
  if (rows.some(row => row.merged_score === null || row.merged_score === undefined || row.merged_score === '')) {
    scoreFilter.add(new Option('Not scored', '__missing__'));
  }
  if (rows.some(row => !String(row.status || '').trim())) {
    stageFilter.add(new Option('Not specified', '__missing__'));
  }
}

function render() {
  const score = $('scoreFilter').value;
  const stage = $('stageFilter').value;
  const rows = allRows.filter(row => {
    const scoreMatches = !score ||
      (score === '__missing__'
        ? row.merged_score === null || row.merged_score === undefined || row.merged_score === ''
        : String(row.merged_score) === score);
    const rowStage = String(row.status || '').trim();
    const stageMatches = !stage || (stage === '__missing__' ? !rowStage : rowStage === stage);
    return scoreMatches && stageMatches;
  });
  if (detailSort.key) {
    const direction = detailSort.direction === 'asc' ? 1 : -1;
    rows.sort((left, right) => {
      let comparison;
      if (detailSort.key === 'score') {
        const leftScore = Number(left.merged_score);
        const rightScore = Number(right.merged_score);
        const leftMissing = left.merged_score === null || left.merged_score === undefined ||
          left.merged_score === '' || !Number.isFinite(leftScore);
        const rightMissing = right.merged_score === null || right.merged_score === undefined ||
          right.merged_score === '' || !Number.isFinite(rightScore);
        if (leftMissing || rightMissing) {
          return leftMissing === rightMissing ? 0 : leftMissing ? 1 : -1;
        }
        comparison = leftScore - rightScore;
      } else {
        const leftStage = String(left.status || '').trim();
        const rightStage = String(right.status || '').trim();
        if (!leftStage || !rightStage) {
          if (!leftStage && !rightStage) return 0;
          return leftStage ? -1 : 1;
        }
        comparison = leftStage.localeCompare(rightStage, undefined, { sensitivity: 'base' });
      }
      if (comparison === 0) {
        return String(left.merged_topic || '').localeCompare(
          String(right.merged_topic || ''),
          undefined,
          { sensitivity: 'base' }
        );
      }
      return comparison * direction;
    });
  }
  const body = $('detailRows');
  body.replaceChildren();
  rows.forEach((item, index) => {
    const row = document.createElement('tr');
    addCell(row, index + 1, 'row-number');
    if (kind !== 'company') addCell(row, item.company_name);
    addCell(row, item.merged_topic || 'Unassigned initiative');
    addCell(row, item.merged_score);
    addCell(row, item.status, 'stage-cell');

    const explanation = item.ai_explanation || '';
    addCell(row, explanation ? `${explanation.slice(0, 180)}${explanation.length > 180 ? '…' : ''}` : 'No AI explanation available', 'evidence-preview');

    const action = document.createElement('td');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ghost know-more';
    button.textContent = item.has_source_chunk ? 'Know more' : 'No chunk';
    button.disabled = !item.has_source_chunk;
    button.onclick = () => openEvidence(item, button);
    action.appendChild(button);
    row.appendChild(action);
    body.appendChild(row);
  });
  $('resultCount').textContent = `${rows.length} ${rows.length === 1 ? 'row' : 'rows'}`;
  if (!rows.length) {
    $('loadError').textContent = allRows.length
      ? 'No initiatives match the selected score and implementation stage.'
      : kind === 'company'
        ? `No initiatives found for ${value} in ${source.toUpperCase()} results.`
        : 'No initiatives found for this group in the selected results.';
    $('loadError').classList.remove('hidden');
  } else {
    $('loadError').classList.add('hidden');
  }
  document.querySelectorAll('.table-sort').forEach(button => {
    const active = detailSort.key === button.dataset.sortKey;
    const direction = active ? detailSort.direction : null;
    button.classList.toggle('active', active);
    button.textContent = active ? (direction === 'asc' ? '↑' : '↓') : '↕';
    button.setAttribute('aria-label', `${button.title}; currently ${active ? direction + 'ending' : 'unsorted'}`);
    const header = button.closest('th');
    if (active) {
      header.setAttribute('aria-sort', direction === 'asc' ? 'ascending' : 'descending');
    } else {
      header.removeAttribute('aria-sort');
    }
  });
}

async function loadDetails() {
  if (!['company', 'initiative'].includes(kind) || !value) {
    throw new Error('This detail link is missing a company or initiative selection.');
  }

  $('detailKind').textContent = kind === 'company' ? 'COMPANY INITIATIVES' : 'INITIATIVE COMPANIES';
  $('detailTitle').textContent = value;
  $('detailDescription').textContent = kind === 'company'
    ? 'All initiatives recorded for this company, with scores, implementation stages and AI explanations.'
    : 'Companies and source initiatives associated with this initiative group.';

  const loadingStatus = $('detailLoading');
  setLoading(loadingStatus, 'Loading initiatives…', true);
  loadingStatus.classList.remove('hidden');
  const query = new URLSearchParams({ source, detail: '1', kind, value });
  for (const [key, filterValue] of params) {
    if (!['source', 'detail', 'kind', 'value'].includes(key)) {
      query.set(key, filterValue);
    }
  }
  const response = await fetch(`/api/data?${query}`);
  const result = await response.json();
  if (!response.ok || result.error) throw new Error(result.error || `Dashboard request failed (${response.status})`);
  loadingStatus.classList.add('hidden');
  delete loadingStatus.dataset.loading;
  $('dataCacheStatus').textContent = response.headers.get('X-Dashboard-Cache') === 'stale'
    ? 'Showing saved data; Neon is refreshing it for your next visit.'
    : '';
  const rows = result.rows || [];
  const matches = rows.filter(row => row.merged_topic?.trim() && (kind === 'company'
    ? row.company_name === value
    : row.initiative_group === value));
  matches.sort((left, right) =>
    String(left.company_name || '').localeCompare(String(right.company_name || '')) ||
    String(left.merged_topic || '').localeCompare(String(right.merged_topic || ''))
  );
  allRows = matches.filter(matchesCross);
  showCross(matches.length);
  populateFilters(allRows);
  render();
}

$('scoreFilter').addEventListener('change', render);
$('stageFilter').addEventListener('change', render);
$('clearDetailFilters').addEventListener('click', () => {
  $('scoreFilter').value = '';
  $('stageFilter').value = '';
  render();
});
document.querySelectorAll('.table-sort').forEach(button => {
  button.addEventListener('click', () => {
    const key = button.dataset.sortKey;
    detailSort = {
      key,
      direction: detailSort.key === key && detailSort.direction === 'asc' ? 'desc' : 'asc'
    };
    render();
  });
});
$('backLink').addEventListener('click', event => {
  if (document.referrer.startsWith(location.origin)) {
    event.preventDefault();
    history.back();
  }
});
$('closeEvidence').addEventListener('click', () => $('evidenceModal').classList.add('hidden'));
$('evidenceModal').addEventListener('click', event => {
  if (event.target === $('evidenceModal')) $('evidenceModal').classList.add('hidden');
});
$('closeSummary').addEventListener('click', () => $('summaryModal').classList.add('hidden'));
$('summaryModal').addEventListener('click', event => {
  if (event.target === $('summaryModal')) $('summaryModal').classList.add('hidden');
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    $('evidenceModal').classList.add('hidden');
    $('summaryModal').classList.add('hidden');
  }
});

function currentDashboardFilters() {
  const filters = {};
  for (const [key, filterValue] of params) {
    if (!['source', 'detail', 'kind', 'value'].includes(key) && filterValue) {
      filters[key] = filterValue;
    }
  }
  return filters;
}

function appendFormattedText(parent, text) {
  for (const [index, segment] of text.split(/(\*\*[^*]+\*\*)/g).entries()) {
    if (!segment) continue;
    if (index % 2 === 1) {
      const strong = document.createElement('strong');
      strong.textContent = segment.slice(2, -2);
      parent.appendChild(strong);
    } else {
      parent.appendChild(document.createTextNode(segment));
    }
  }
}

function renderSummary(markdown) {
  const root = $('summaryText');
  root.replaceChildren();
  let list = null;
  let table = null;

  const closeList = () => { list = null; };
  const closeTable = () => { table = null; };
  const appendTableRow = (section, cells, heading = false) => {
    const row = document.createElement('tr');
    for (const value of cells) {
      const cell = document.createElement(heading ? 'th' : 'td');
      appendFormattedText(cell, value);
      row.appendChild(cell);
    }
    section.appendChild(row);
  };

  for (const rawLine of markdown.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || /^[-*_]{3,}$/.test(line)) {
      closeList();
      closeTable();
      continue;
    }

    if (line.startsWith('|') && line.endsWith('|')) {
      closeList();
      const cells = line.slice(1, -1).split('|').map(cell => cell.trim());
      if (cells.every(cell => /^:?-{3,}:?$/.test(cell))) continue;
      if (!table) {
        table = document.createElement('table');
        table.className = 'summary-table';
        const head = document.createElement('thead');
        appendTableRow(head, cells, true);
        table.appendChild(head);
        const body = document.createElement('tbody');
        table.appendChild(body);
        root.appendChild(table);
      } else {
        appendTableRow(table.tBodies[0], cells);
      }
      continue;
    }
    closeTable();

    const heading = line.match(/^(#{1,3})\s+(.+)$|^\*\*(.+)\*\*$/);
    if (heading) {
      closeList();
      const element = document.createElement(heading[1]?.length === 1 ? 'h2' : 'h3');
      appendFormattedText(element, heading[2] || heading[3]);
      root.appendChild(element);
      continue;
    }

    const bullet = line.match(/^(?:[-*]\s+|\d+[.)]\s+)(.+)$/);
    if (bullet) {
      if (!list) {
        list = document.createElement('ul');
        root.appendChild(list);
      }
      const item = document.createElement('li');
      appendFormattedText(item, bullet[1]);
      list.appendChild(item);
      continue;
    }

    closeList();
    const paragraph = document.createElement('p');
    appendFormattedText(paragraph, line);
    root.appendChild(paragraph);
  }
}

$('generateExecutiveSummary').addEventListener('click', async () => {
  const button = $('generateExecutiveSummary');
  const status = $('summaryStatus');
  button.disabled = true;
  button.dataset.loading = 'true';
  button.textContent = 'Generating…';
  status.textContent = kind === 'company'
    ? `Preparing a brief for ${allRows.length} initiatives at ${value}…`
    : 'Generating a summary for the current dashboard view…';
  status.classList.remove('error');
  try {
    const response = await fetch('/api/executive-summary', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        source,
        filters: currentDashboardFilters(),
        scope: { kind, value }
      })
    });
    const result = await response.json();
    if (!response.ok || result.error) {
      throw new Error(result.error || `Summary request failed (${response.status})`);
    }

    $('summaryTitle').textContent = result.title || `${result.source.toUpperCase()} executive summary`;
    const sourceNote = `Source: Annual report${result.report_year ? ` ${result.report_year}` : ''}`;
    $('summaryMeta').textContent = result.scope?.kind === 'company'
      ? `${result.initiative_count} AI initiatives · ${sourceNote} · Generated ${result.generated_at}`
      : `${result.company_count} companies · ${result.initiative_count} AI initiatives · ${sourceNote} · Generated ${result.generated_at}`;
    renderSummary(result.summary);
    const binary = atob(result.pdf_base64);
    const bytes = Uint8Array.from(binary, character => character.charCodeAt(0));
    const link = $('downloadSummary');
    if (link.dataset.objectUrl) URL.revokeObjectURL(link.dataset.objectUrl);
    link.dataset.objectUrl = URL.createObjectURL(new Blob([bytes], { type: 'application/pdf' }));
    link.href = link.dataset.objectUrl;
    link.classList.remove('hidden');
    $('summaryModal').classList.remove('hidden');
    $('closeSummary').focus();
    status.textContent = 'Summary ready. PDF below.';
  } catch (error) {
    status.textContent = error.message || 'Executive summary generation failed.';
    status.classList.add('error');
  } finally {
    button.disabled = false;
    delete button.dataset.loading;
    button.textContent = 'Generate summary';
  }
});

loadDetails().catch(error => {
  $('detailLoading').classList.add('hidden');
  delete $('detailLoading').dataset.loading;
  $('loadError').textContent = error.message;
  $('loadError').classList.remove('hidden');
  $('detailDescription').textContent = 'The detail view could not be loaded.';
});

document.querySelectorAll('.source').forEach(button => {
  button.classList.toggle('active', button.dataset.source === source);
  button.addEventListener('click', () => {
    if (button.dataset.source === source) return;
    const next = new URLSearchParams(location.search);
    next.set('source', button.dataset.source);
    location.search = next.toString();
  });
});
$('theme').addEventListener('click', () => document.body.classList.toggle('dark'));

if (kind === 'company') document.getElementById('companyHeading')?.remove();
