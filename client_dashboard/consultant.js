const $ = id => document.getElementById(id);
let source = new URLSearchParams(location.search).get('source') === 'qwen' ? 'qwen' : 'jev';
let client = null;
let analysis = null;
let pitch = null;
let pitchError = '';
let selected = null;
let filter = 'all';
let showAll = false;
let conversation = [];
// Replies for an earlier company or data set are dropped when this has moved on.
let version = 0;

function make(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function button(className, text, onClick) {
  const element = make('button', className, text);
  element.type = 'button';
  element.onclick = onClick;
  return element;
}

const crore = value => value === null ? 'revenue not recorded' : `₹${new Intl.NumberFormat('en-IN').format(value)} crore`;
const themeName = theme => theme === 'Other AI initiatives' ? 'More AI use cases' : theme;
const companiesLabel = count => `${count} ${count === 1 ? 'company' : 'companies'}`;

async function post(path, body) {
  const response = await fetch(`/api/consultant/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok || result.error) throw new Error(result.error || `Request failed (${response.status})`);
  return result;
}

async function openEvidence(record) {
  const meta = `Annual report · ${record.company} · ${crore(record.revenue)} · ${record.stage}`;
  $('evidenceTitle').textContent = record.topic;
  $('evidenceMeta').textContent = meta;
  $('evidenceExplanation').textContent = record.explanation || '';
  $('evidenceChunk').textContent = record.has_source_chunk ? 'Loading…' : 'No source text is available.';
  $('evidenceModal').classList.remove('hidden');
  $('closeEvidence').focus();
  if (!record.has_source_chunk) return;
  const query = new URLSearchParams({
    source: analysis.source, company: record.source_company, topic: record.topic_raw
  });
  let text;
  try {
    const response = await fetch(`/api/evidence?${query}`);
    const result = await response.json();
    if (!response.ok || result.error) throw new Error('unavailable');
    text = result.evidence.original_chunk_text || 'No source text is available.';
    if (result.evidence.page_ranges) $('evidenceMeta').textContent = `${meta} · Pages ${result.evidence.page_ranges}`;
  } catch (error) {
    text = 'The source text could not be loaded.';
  }
  if ($('evidenceTitle').textContent === record.topic) $('evidenceChunk').textContent = text;
}

function renderSummary() {
  $('pitchHeadline').textContent = pitch?.headline || 'The AI that companies your size are putting to work';
  $('pitchSituation').textContent = pitch?.situation || '';
  const companies = analysis.active_peer_count;
  const useCases = analysis.initiative_count;
  const live = analysis.initiatives.filter(item => item.stage === 'implemented').length;
  const stats = [
    [companies, 'companies up to your size using AI',
      `There ${companies === 1 ? 'is' : 'are'} ${companiesLabel(companies)} with revenue up to ${crore(Math.round(analysis.ceiling))} using AI.`],
    [useCases, 'real use cases to learn from',
      `${companies === 1 ? 'This company reports' : `These ${companies} companies report`} ${useCases} AI ${useCases === 1 ? 'initiative' : 'initiatives'} you can learn from.`],
    [live, 'already in day-to-day operation',
      `${live} of those ${useCases} AI initiatives ${live === 1 ? 'is' : 'are'} already in day-to-day use.`]
  ];
  $('stats').replaceChildren(...stats.map(([value, label, meaning], index) => {
    const stat = make('div', 'stat');
    const tip = make('p', 'tip', meaning);
    tip.id = `statHelp${index}`;
    tip.setAttribute('role', 'tooltip');
    // Opens on hover, keyboard focus or tap; Esc closes it.
    const help = button('help', '?', () => help.focus());
    help.setAttribute('aria-label', `What does "${label}" mean?`);
    help.setAttribute('aria-describedby', tip.id);
    help.onkeydown = event => { if (event.key === 'Escape') help.blur(); };
    stat.append(make('strong', '', value), help, tip, make('span', '', label));
    return stat;
  }));
  $('peerNote').textContent = analysis.known
    ? `${analysis.known.name} was found in our database. Your report below comes from the ${analysis.known.report}.`
    : analysis.matched_company
    ? `We also found published AI work for ${analysis.matched_company} and marked those areas as your strengths.`
    : 'Based on published company reports. Your own AI work may go beyond what is published.';
}

function renderOptions() {
  const most = Math.max(1, ...analysis.themes.filter(theme => theme.priority).map(theme => theme.peer_companies));
  $('themes').replaceChildren(...analysis.themes.map(theme => {
    const option = button('option', undefined, () => {
      selected = theme.theme;
      filter = 'all';
      showAll = false;
      renderOptions();
      renderPanel();
    });
    option.setAttribute('role', 'tab');
    option.setAttribute('aria-selected', String(theme.theme === selected));
    const meter = make('span', 'meter');
    const bar = make('i');
    bar.style.width = `${Math.min(100, 100 * theme.peer_companies / most)}%`;
    meter.append(bar);
    option.append(
      make('span', 'tag', analysis.known || !theme.already_active ? theme.tier : `${theme.tier} · your strength`),
      make('b', '', themeName(theme.theme)),
      meter,
      make('small', '', `Used by ${companiesLabel(theme.peer_companies)}`)
    );
    return option;
  }));
}

function exampleCard(record) {
  const card = make('article', 'example');
  const actions = make('div', 'actions');
  actions.append(
    button('primary', 'How do we do this?', () => ask(
      `How can we implement "${record.topic}", as ${record.company} has?`,
      { company: record.company, topic: record.topic }
    )),
    button('ghost', 'Source', () => openEvidence(record))
  );
  card.append(
    make('span', `pill${record.stage === 'implemented' ? ' live' : ''}`,
      record.stage === 'implemented' ? 'In operation' : record.stage),
    make('b', '', record.topic),
    make('small', '', `${record.company} · ${crore(record.revenue)}`),
    make('p', '', record.explanation || ''),
    actions
  );
  return card;
}

function renderPanel() {
  const panel = $('panel');
  const theme = analysis.themes.find(item => item.theme === selected);
  panel.classList.toggle('hidden', !theme);
  if (!theme) return;

  const head = make('div', 'panel-head');
  head.append(make('h3', '', themeName(theme.theme)));
  if (theme.priority) {
    head.append(button('primary', 'Build my plan for this', () => ask(
      `Give us a step-by-step plan to start using AI in ${theme.theme}.`
    )));
  }
  panel.replaceChildren(head);

  if (theme.priority) {
    const advice = pitch?.priorities.find(item => item.theme === theme.theme);
    const track = make('div', 'track');
    [['1 · How it can help you', advice?.benefit], ['2 · Where to start', advice?.first_step], ['3 · Train your team', advice?.training]]
      .forEach(([title, text]) => {
        const step = make('div', 'step');
        step.append(make('b', '', title));
        if (text) step.append(make('p', '', text));
        else if (!pitch && !pitchError) step.append(make('div', 'shimmer'), make('div', 'shimmer'));
        else step.append(make('p', 'fine', 'Ask the consultant for this.'));
        track.append(step);
      });
    panel.append(track);
    if (pitchError) {
      panel.append(make('p', 'fine', pitchError), button('ghost', 'Try again', loadPitch));
    }
  }

  const all = analysis.initiatives.filter(item => item.theme === theme.theme);
  const records = all.filter(item =>
    filter === 'all' || (filter === 'live' ? item.stage === 'implemented' : item.close_peer));
  const examplesHead = make('div', 'examples-head');
  const filters = make('div', 'filters');
  [['all', 'All'], ['live', 'In operation'], ['close', 'Close to my size']].forEach(([key, label]) => {
    const chip = button('', label, () => {
      filter = key;
      showAll = false;
      renderPanel();
    });
    chip.setAttribute('aria-pressed', String(filter === key));
    filters.append(chip);
  });
  examplesHead.append(make('h4', '', `Who is doing it (${records.length})`), filters);
  const examples = make('div', 'examples');
  examples.append(...records.slice(0, showAll ? records.length : 4).map(exampleCard));
  panel.append(examplesHead, examples);
  if (!records.length) panel.append(make('p', 'fine', 'No published examples match this filter.'));
  if (!showAll && records.length > 4) {
    panel.append(button('ghost more', `Show all ${records.length}`, () => {
      showAll = true;
      renderPanel();
    }));
  }
}

function ownCard(record) {
  const card = make('article', 'example');
  const actions = make('div', 'actions');
  actions.append(button('ghost', 'Source', () => openEvidence(record)));
  card.append(
    make('span', `pill${record.stage === 'implemented' ? ' live' : ''}`,
      record.stage === 'implemented' ? 'In operation' : record.stage),
    make('b', '', record.topic),
    make('small', '', `${themeName(record.theme)}${record.score ? ` · score ${record.score}/5` : ''}`),
    make('p', '', record.explanation || ''),
    actions
  );
  return card;
}

function renderOwn() {
  const known = analysis.known;
  $('ownSection').classList.toggle('hidden', !known);
  if (!known) return;
  document.querySelector('.verdict').after($('ownSection'));
  $('ownKicker').textContent = `FROM THE ${known.report.toUpperCase()}`;
  $('ownTitle').textContent = known.name;
  const tiles = [
    [known.initiative_count, 'AI initiatives'],
    [known.stages.implemented, 'AI initiatives implemented'],
    [known.stages.pilot + known.stages.planned, 'pilot or planned'],
    [known.average_score === null ? '—' : known.average_score, 'avg AI initiatives score out of 5']
  ];
  $('ownStats').replaceChildren(...tiles.map(([value, label]) => {
    const stat = make('div');
    stat.append(make('strong', '', value), make('span', '', label));
    return stat;
  }));
  $('ownThemes').replaceChildren(...known.themes.map(item =>
    make('span', '', `${themeName(item.theme)} · ${item.count}`)));
  const records = analysis.own_initiatives;
  const list = $('ownList');
  const draw = all => {
    list.replaceChildren(...records.slice(0, all ? records.length : 4).map(ownCard));
    if (!all && records.length > 4) {
      list.append(button('ghost more', `Show all ${records.length}`, () => draw(true)));
    }
  };
  draw(false);
}

function renderSuggestions(questions) {
  $('suggestions').replaceChildren(...questions.map(question => button('', question, () => ask(question))));
}

async function loadPitch() {
  const current = version;
  pitch = null;
  pitchError = '';
  renderPanel();
  try {
    const result = await post('pitch', client);
    if (current !== version) return;
    pitch = result;
  } catch (error) {
    if (current !== version) return;
    pitchError = error.message;
  }
  renderSummary();
  renderPanel();
}

async function analyse() {
  const current = ++version;
  searching = true;
  syncSubmit();
  $('askButton').disabled = false;
  $('formStatus').classList.remove('error');
  $('formStatus').textContent = 'Looking at companies up to your size…';
  $('results').classList.add('hidden');
  try {
    const result = await post('peers', client);
    if (current !== version) return;
    analysis = result;
  } catch (error) {
    if (current !== version) return;
    $('formStatus').textContent = error.message;
    $('formStatus').classList.add('error');
    searching = false;
    syncSubmit();
    return;
  }
  searching = false;
  syncSubmit();
  if (!analysis.initiatives.length) {
    $('formStatus').textContent = 'We have no published examples at this revenue level yet. Try a higher figure.';
    return;
  }
  $('formStatus').textContent = '';
  pitch = null;
  pitchError = '';
  conversation = [];
  const asked = wanted;
  wanted = null;
  const found = analysis.themes.some(theme => theme.theme === asked);
  selected = found ? asked : analysis.themes[0].theme;
  if (asked && !found) {
    $('formStatus').textContent = `No published ${asked} examples up to this revenue yet, so the most used area is shown.`;
  }
  filter = 'all';
  showAll = false;
  $('chat').replaceChildren(make('div', 'reply', analysis.known
    ? `Hello! I've read ${analysis.known.name}'s ${analysis.known.report} and compared it with companies up to your size. Pick a next step and press “How do we do this?”, or ask me how to build on what you already run.`
    : `Hello! I've looked at what companies up to your size are doing with AI. Pick any example and press “How do we do this?”, or ask me anything about getting started at ${analysis.company}.`));
  renderSummary();
  renderOptions();
  renderPanel();
  renderOwn();
  renderSuggestions(['What should we start with?', 'Give us a 90-day plan', 'What team do we need?']);
  $('intro').classList.add('hidden');
  $('results').classList.remove('hidden');
  (found ? $('panel') : $('results')).scrollIntoView({ behavior: 'smooth' });
  loadPitch();
}

function answerElement(result) {
  const reply = make('div', 'reply');
  if (result.web_sources.length) reply.append(make('span', 'pill web', 'Searched the web'));
  if (result.web_note) reply.append(make('p', 'fine', result.web_note));
  reply.append(make('p', '', result.summary));
  result.sections.forEach(section => {
    const list = make(section.steps ? 'ol' : 'ul');
    list.append(...section.points.map(point => make('li', '', point)));
    reply.append(make('h5', '', section.title), list);
  });
  const records = [
    ...result.evidence_ids.map(id => analysis.initiatives.find(item => item.id === id)).filter(Boolean),
    ...result.records
  ];
  if (records.length || result.web_sources.length) {
    const sources = make('div', 'sources');
    sources.append(make('b', '', 'Sources'));
    sources.append(...records.map(record =>
      button('link', `Annual report · ${record.company}: ${record.topic} ↗`, () => openEvidence(record))));
    sources.append(...result.web_sources.map(item => {
      const link = make('a', 'link', `${item.type} · ${item.title} (${item.site}) ↗`);
      link.href = item.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      return link;
    }));
    reply.append(sources);
  }
  const followups = make('div', 'followups');
  followups.append(...result.followups.map(question => button('', question, () => ask(question))));
  reply.append(followups);
  return reply;
}

async function ask(question, focus) {
  if ($('askButton').disabled) return;
  const current = version;
  $('askButton').disabled = true;
  $('suggestions').replaceChildren();
  const asked = make('div', 'you', question);
  const waiting = make('div', 'reply');
  waiting.append(make('p', '', 'Working out your plan…'), make('div', 'shimmer'), make('div', 'shimmer'));
  $('chat').append(asked, waiting);
  $('chat').scrollTop = $('chat').scrollHeight;
  if (window.matchMedia('(max-width: 1080px)').matches) $('advisor').scrollIntoView({ behavior: 'smooth' });
  try {
    const result = await post('ask', { ...client, question, focus, history: conversation });
    if (current !== version) return;
    waiting.replaceWith(answerElement(result));
    conversation.push({
      question,
      answer: [result.summary, ...result.sections.map(section => `${section.title}: ${section.points.join(' ')}`)].join(' ')
    });
    $('question').value = '';
    // Show the answer from its first line, not its last.
    $('chat').scrollTop = asked.offsetTop - $('chat').offsetTop;
  } catch (error) {
    if (current !== version) return;
    waiting.replaceChildren(make('p', '', error.message), button('link', 'Try again', () => {
      asked.remove();
      waiting.remove();
      ask(question, focus);
    }));
  }
  $('askButton').disabled = false;
}

let directory = [];
let revenueTyped = false;
const squash = text => text.toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9]/g, '').replace(/(limited|ltd)$/, '');

function knownCompany(name) {
  const key = squash(name);
  if (key.length < 3) return null;
  const exact = directory.find(item => squash(item.name) === key);
  if (exact) return exact;
  const near = key.length >= 5 ? directory.filter(item => squash(item.name).startsWith(key)) : [];
  return near.length === 1 ? near[0] : null;
}

// The button stays faded until there is both a company name and a revenue, and while a search runs.
let searching = false;
// The area clicked under "What you can explore", opened once the results arrive.
let wanted = null;
const MIN_REVENUE = 10; // ₹ crore
// A typed revenue must reach the minimum; a listed company keeps its own reported figure.
function revenueAllowed(revenue) {
  const listed = knownCompany($('companyName').value);
  return revenue >= MIN_REVENUE || Boolean(listed && revenue > 0 && revenue === listed.revenue);
}
function syncSubmit() {
  $('explore').classList.toggle('hidden', !$('companyName').value.trim());
  $('submitButton').disabled = searching || !$('companyName').value.trim() || !revenueAllowed(Number($('revenue').value));
}

function noteKnown() {
  const match = knownCompany($('companyName').value);
  const status = $('formStatus');
  status.classList.remove('error');
  if (!match) {
    if (status.dataset.known) status.textContent = '';
    delete status.dataset.known;
    syncSubmit();
    return match;
  }
  if (!revenueTyped && match.revenue !== null) $('revenue').value = match.revenue;
  status.dataset.known = '1';
  status.textContent = `${match.name} is in our database. We will open its Annual report 2025-2026${match.revenue !== null ? ` (revenue ${crore(match.revenue)})` : ''}.`;
  syncSubmit();
  return match;
}

async function loadDirectory() {
  try {
    directory = (await post('companies', { source })).companies;
  } catch (error) {
    directory = [];
  }
  const count = directory.length;
  $('introStats').replaceChildren(...[
    [count || '—', 'companies in our database'],
    ['2025-26', 'Annual reports analysed'],
    ['6', 'AI areas to explore']
  ].map(([value, label]) => {
    const tile = make('div');
    tile.append(make('strong', '', value), make('span', '', label));
    return tile;
  }));
  const picks = ['Max Healthcare Institute Ltd.', 'Cipla Ltd.', 'Zydus Lifesciences Ltd.', 'Dr. Lal Pathlabs Ltd.']
    .filter(name => directory.some(item => item.name === name));
  $('tryRow').replaceChildren(make('span', '', 'Try one:'), ...picks.map(name => button('', name.replace(/ (Ltd\.|Limited)$/, ''), () => {
    choose(name);
    $('consultForm').requestSubmit();
  })));
}

const box = $('suggest');
let active = -1;

function choose(name) {
  $('companyName').value = name;
  revenueTyped = false;
  box.classList.add('hidden');
  noteKnown();
}

function showSuggestions() {
  const typed = squash($('companyName').value);
  box.replaceChildren();
  active = -1;
  if (!typed) {
    box.classList.add('hidden');
    return;
  }
  const starts = directory.filter(item => squash(item.name).startsWith(typed));
  const inside = directory.filter(item => !squash(item.name).startsWith(typed) && squash(item.name).includes(typed));
  const matches = [...starts, ...inside].slice(0, 8);
  box.classList.toggle('hidden', !matches.length);
  matches.forEach(item => {
    const entry = make('button', 'suggestion');
    entry.type = 'button';
    entry.setAttribute('role', 'option');
    entry.append(make('b', '', item.name), make('small', '', item.revenue === null ? '' : crore(item.revenue)));
    entry.addEventListener('mousedown', event => {
      event.preventDefault();
      choose(item.name);
    });
    box.append(entry);
  });
}

$('companyName').addEventListener('input', () => { showSuggestions(); noteKnown(); });
$('companyName').addEventListener('focus', showSuggestions);
$('companyName').addEventListener('blur', () => setTimeout(() => box.classList.add('hidden'), 120));
$('companyName').addEventListener('keydown', event => {
  const entries = [...box.children];
  if (!entries.length || box.classList.contains('hidden')) return;
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    active = (active + (event.key === 'ArrowDown' ? 1 : -1) + entries.length) % entries.length;
    entries.forEach((entry, index) => entry.classList.toggle('active', index === active));
    entries[active].scrollIntoView({ block: 'nearest' });
  } else if (event.key === 'Enter' && active >= 0) {
    event.preventDefault();
    choose(entries[active].querySelector('b').textContent);
  } else if (event.key === 'Escape') {
    box.classList.add('hidden');
  }
});
$('companyName').addEventListener('change', noteKnown);
$('revenue').addEventListener('input', () => { revenueTyped = $('revenue').value !== ''; syncSubmit(); });
$('revenue').addEventListener('change', () => {
  const value = $('revenue').value;
  if (value && !revenueAllowed(Number(value))) {
    $('formStatus').textContent = `Annual revenue starts from ₹${MIN_REVENUE} crore.`;
  }
});
$('consultForm').addEventListener('submit', event => {
  event.preventDefault();
  const name = $('companyName').value.trim();
  const match = knownCompany(name);
  let revenue = Number($('revenue').value);
  if (!$('revenue').value && match && match.revenue !== null) revenue = match.revenue;
  if (!name || !revenueAllowed(revenue)) {
    $('formStatus').textContent = `Enter your annual revenue, ₹${MIN_REVENUE} crore or more.`;
    $('formStatus').classList.add('error');
    return;
  }
  client = { source, company: match ? match.name : name, revenue };
  analyse();
});
$('explore').addEventListener('click', event => {
  const area = event.target.closest('button[data-theme]');
  if (!area) return;
  if (!(Number($('revenue').value) > 0)) {
    $('formStatus').classList.remove('error');
    $('formStatus').textContent = `Enter your annual revenue to explore ${area.dataset.theme}.`;
    $('revenue').focus();
    return;
  }
  wanted = area.dataset.theme;
  $('consultForm').requestSubmit();
});
loadDirectory();
// The browser may restore typed values when you come back to the page.
window.addEventListener('pageshow', syncSubmit);
$('askForm').addEventListener('submit', event => {
  event.preventDefault();
  const question = $('question').value.trim();
  if (question) ask(question);
});
$('closeEvidence').addEventListener('click', () => $('evidenceModal').classList.add('hidden'));
$('evidenceModal').addEventListener('click', event => {
  if (event.target === $('evidenceModal')) $('evidenceModal').classList.add('hidden');
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') $('evidenceModal').classList.add('hidden');
});
$('theme').addEventListener('click', () => document.body.classList.toggle('dark'));
document.querySelectorAll('.source').forEach(item => {
  item.classList.toggle('active', item.dataset.source === source);
  item.addEventListener('click', () => {
    source = item.dataset.source;
    document.querySelectorAll('.source').forEach(other => other.classList.toggle('active', other === item));
    if (client) {
      client = { ...client, source };
      analyse();
    }
    loadDirectory();
  });
});
