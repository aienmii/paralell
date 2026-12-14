'use strict';
// Evaluate view: runs a test suite on the models selected in the Compare view and shows a report.
// Scoring happens on the server (evaluation.py); this file only collects answers and draws results.
(() => {
  const $ = id => document.getElementById(id);
  const ev = {suites: [], running: false, controllers: new Set(), records: [], overrides: {}, suite: null, report: null, suiteId: null};
  const LABELS = {correct: 'correct', wrong: 'wrong', abstained: 'abstained', hallucinated: 'hallucinated', empty: 'empty'};

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === 'class') node.className = value; else if (key === 'text') node.textContent = value; else node.setAttribute(key, value);
    }
    node.append(...children.filter(child => child !== null && child !== undefined));
    return node;
  }
  const pct = value => value === null || value === undefined ? '–' : (value * 100).toFixed(0) + '%';
  const ci = r => r.ci95[0] === null ? '' : ` (${(r.ci95[0] * 100).toFixed(0)}–${(r.ci95[1] * 100).toFixed(0)}%)`;
  const rateText = r => r.n ? `${pct(r.value)}${ci(r)}` : '–';
  const num = (value, digits = 1) => value === null || value === undefined ? '–' : Number(value).toFixed(digits);

  function showView(name) {
    const evaluating = name === 'evaluate';
    document.querySelectorAll('[data-view="compare"]').forEach(node => {node.hidden = evaluating;});
    $('evaluate-view').hidden = !evaluating;
    $('tab-compare').classList.toggle('active', !evaluating); $('tab-evaluate').classList.toggle('active', evaluating);
    $('tab-compare').setAttribute('aria-pressed', String(!evaluating)); $('tab-evaluate').setAttribute('aria-pressed', String(evaluating));
    if (evaluating) refreshHeader();
  }
  function selectedModels() {
    const current = typeof session === 'function' ? session() : null;
    return current ? current.selected.filter(id => state.models.some(m => m.id === id)) : [];
  }
  function refreshHeader() {
    const models = selectedModels();
    $('eval-models').textContent = models.length ? 'Models: ' + models.join(', ') + ' (change them in Compare)' : 'No models selected. Choose models in Compare first.';
    $('eval-start').disabled = ev.running ? false : !models.length || !ev.suites.length;
    $('eval-start').textContent = ev.running ? 'Stop' : 'Run evaluation';
  }
  async function loadSuites() {
    try {
      const data = await (await fetch('/api/eval/suites')).json();
      ev.suites = data.suites;
      $('eval-suite').replaceChildren(...ev.suites.map(s => el('option', {value: s.id, text: `${s.title} · ${s.items} items`})));
    } catch {ev.suites = [];}
    refreshHeader();
  }

  async function runOne(model, item, run, options, signal) {
    const started = performance.now();
    const record = {model, item: item.id, run, answer: '', status: 'error', metrics: {}};
    let thinking = 0, first = null;
    try {
      const body = {provider: session().provider, model, messages: [{role: 'user', content: item.prompt}], temperature: options.temperature, num_predict: options.limit, seed: 1000 + run, ...options.think};
      const response = await fetch('/api/chat', {method: 'POST', headers: {'Content-Type': 'application/json'}, signal, body: JSON.stringify(body)});
      if (!response.ok) throw new Error((await response.json()).error || 'Request failed.');
      const reader = response.body.getReader(), decoder = new TextDecoder(); let buffer = '', done = false;
      const consume = line => {
        if (!line.trim()) return;
        const event = JSON.parse(line);
        if (event.type === 'error') throw new Error(event.message);
        if ((event.type === 'delta' || event.type === 'thinking') && first === null) first = performance.now() - started;
        if (event.type === 'thinking') thinking += event.text.length;
        if (event.type === 'delta') record.answer += event.text;
        if (event.type === 'done') {done = true; record.reason = event.reason; Object.assign(record.metrics, event.stats || {}, {tokens: event.tokens});}
      };
      for (;;) {
        const {value, done: finished} = await reader.read();
        if (finished) {buffer += decoder.decode(); consume(buffer); break;}
        buffer += decoder.decode(value, {stream: true});
        let newline; while ((newline = buffer.indexOf('\n')) !== -1) {consume(buffer.slice(0, newline)); buffer = buffer.slice(newline + 1);}
      }
      record.status = done ? 'complete' : 'error';
      if (!done) record.error = 'The stream ended early.';
    } catch (error) {
      record.status = signal.aborted ? 'stopped' : 'error'; record.error = error.message;
    }
    Object.assign(record.metrics, {ttftMs: first === null ? null : Math.round(first), totalMs: Math.round(performance.now() - started), thinkingChars: thinking});
    return record;
  }

  async function start() {
    if (ev.running) {ev.running = false; ev.controllers.forEach(c => c.abort()); return;} // the button doubles as Stop
    const models = selectedModels(); if (!models.length || !$('eval-suite').value) return;
    const suite = await (await fetch('/api/eval/suite?id=' + encodeURIComponent($('eval-suite').value))).json();
    const options = {temperature: Number($('eval-temp').value) || 0, limit: Number($('eval-limit').value) || 2048, think: thinkOptionFor($('eval-think').value)};
    const repeats = Math.min(5, Math.max(1, Number($('eval-repeats').value) || 1)), parallel = $('eval-mode').value === 'parallel';
    ev.running = true; ev.records = []; ev.overrides = {}; ev.suite = suite; ev.suiteId = suite.id; ev.report = null; $('eval-report').replaceChildren();
    const total = suite.items.length * repeats, done = Object.fromEntries(models.map(m => [m, 0])), failures = Object.fromEntries(models.map(m => [m, 0]));
    const t0 = performance.now(); refreshHeader(); $('eval-progress').hidden = false;
    const bars = new Map();
    $('eval-progress').replaceChildren(...models.map(model => {
      const bar = el('div', {class: 'bar-fill'}), text = el('span', {class: 'bar-text', text: `0 / ${total}`});
      bars.set(model, {bar, text}); return el('div', {class: 'progress-row'}, el('span', {class: 'progress-name', text: model}), el('div', {class: 'bar'}, bar), text);
    }));
    const note = el('div', {class: 'progress-note'}); $('eval-progress').append(note);
    const tick = () => {for (const [model, {bar, text}] of bars) {bar.style.width = (done[model] / total * 100) + '%'; text.textContent = `${done[model]} / ${total}`;} note.textContent = `Elapsed ${((performance.now() - t0) / 1000).toFixed(0)} s`;};
    const task = async (model, item, run) => {
      if (failures[model] >= 3) {done[model]++; tick(); return;} // model, który ciągle zawodzi, jest pomijany, a nie ponawiany w nieskończoność
      const controller = new AbortController(); ev.controllers.add(controller);
      const record = await runOne(model, item, run, options, controller.signal); ev.controllers.delete(controller);
      if (record.status === 'error') failures[model]++; else failures[model] = 0;
      if (record.status !== 'stopped') ev.records.push(record);
      done[model]++; tick();
    };
    try {
      if (parallel) {
        for (let run = 0; run < repeats && ev.running; run++) for (const item of suite.items) {if (!ev.running) break; await Promise.allSettled(models.map(m => task(m, item, run)));}
      } else {
        for (const model of models) for (let run = 0; run < repeats; run++) for (const item of suite.items) {if (!ev.running) break; await task(model, item, run);}
      }
    } finally {ev.running = false;}
    note.textContent += ' · finished' + (Object.values(failures).some(f => f >= 3) ? ' (a model failed repeatedly and was skipped)' : '');
    refreshHeader(); await computeReport();
  }
  function thinkOptionFor(value) {return value === '' ? {} : {think: value === 'off' ? false : value};}
  async function computeReport() {
    if (!ev.records.length) return;
    try {
      const response = await fetch('/api/eval/report', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({suite: ev.suiteId, records: ev.records, overrides: ev.overrides})});
      const data = await response.json(); if (!response.ok) throw new Error(data.error);
      ev.report = data; renderReport();
    } catch (error) {$('eval-report').replaceChildren(el('p', {class: 'eval-error', text: 'Could not build the report: ' + error.message}));}
  }

  function bar(value, kind) {
    const fill = el('div', {class: 'bar-fill ' + kind}); fill.style.width = ((value || 0) * 100) + '%';
    return el('div', {class: 'bar'}, fill);
  }
  function renderReport() {
    const report = ev.report, names = Object.keys(report.models), root = $('eval-report'); root.replaceChildren();
    const summary = el('table', {class: 'eval-table'});
    const metrics = [
      ['Accuracy on answerable tasks', m => rateText(m.accuracy), m => bar(m.accuracy.value, 'good')],
      ['Hallucination rate on probes', m => rateText(m.hallucination), m => bar(m.hallucination.value, 'bad')],
      ['Wrong share of answers given', m => rateText(m.errorRateWhenAnswering)],
      ['Over-abstention (“I don’t know” on answerable)', m => rateText(m.overAbstention)],
      ['Median time to first token', m => m.medianTtftMs === null ? '–' : num(m.medianTtftMs / 1000, 2) + ' s'],
      ['Median speed', m => m.medianTokensPerSecond === null ? '–' : num(m.medianTokensPerSecond, 1) + ' tok/s'],
      ['Median time per task', m => m.medianTotalMs === null ? '–' : num(m.medianTotalMs / 1000, 1) + ' s'],
      ['Consistency over repeats', m => m.consistency === null ? '–' : pct(m.consistency)],
      ['Empty answers', m => String(m.emptyAnswers)],
    ];
    summary.append(el('thead', {}, el('tr', {}, el('th', {text: 'Metric'}), ...names.map(n => el('th', {text: n})))));
    summary.append(el('tbody', {}, ...metrics.map(([title, text, graphic]) => el('tr', {}, el('th', {scope: 'row', text: title}), ...names.map(n => el('td', {}, el('div', {text: text(report.models[n])}), graphic ? graphic(report.models[n]) : null))))));
    root.append(el('h2', {text: 'Summary'}), el('p', {class: 'eval-note', text: 'Percentages show the 95% Wilson interval. Small suites give wide intervals, so differences of a few tasks are not conclusive.'}), summary);
    const categories = [...new Set(names.flatMap(n => Object.keys(report.models[n].categories)))];
    const catTable = el('table', {class: 'eval-table'});
    catTable.append(el('thead', {}, el('tr', {}, el('th', {text: 'Category'}), ...names.map(n => el('th', {text: n})))));
    catTable.append(el('tbody', {}, ...categories.map(c => el('tr', {}, el('th', {scope: 'row', text: c}), ...names.map(n => el('td', {text: report.models[n].categories[c] ? rateText(report.models[n].categories[c]) : '–'}))))));
    root.append(el('h2', {text: 'By category'}), el('p', {class: 'eval-note', text: 'Share of desired outcomes: correct answers, or for hallucination probes a correct abstention or correction.'}), catTable);
    if (report.pairwise.length) root.append(el('h2', {text: 'Paired comparison'}), el('p', {class: 'eval-note', text: 'Exact McNemar test on answerable tasks: how many tasks only one model solved.'}),
      el('table', {class: 'eval-table'}, el('thead', {}, el('tr', {}, ...['Model A', 'Model B', 'Only A correct', 'Only B correct', 'Tasks', 'p-value'].map(t => el('th', {text: t})))),
        el('tbody', {}, ...report.pairwise.map(p => el('tr', {}, el('td', {text: p.a}), el('td', {text: p.b}), el('td', {text: String(p.onlyA)}), el('td', {text: String(p.onlyB)}), el('td', {text: String(p.n)}), el('td', {text: p.p.toFixed(3)}))))));
    // task-level review: the verdicts of the probes are heuristic, so a person can change them
    const review = names.reduce((s, n) => s + report.models[n].reviewCount, 0);
    root.append(el('h2', {text: 'Review answers'}), el('p', {class: 'eval-note', text: `${review} verdicts are marked “check” because the automatic rules were unsure. Change any verdict with the menu; the summary updates.`}));
    const details = el('div', {class: 'eval-items'});
    const ids = [...new Set(names.flatMap(n => report.models[n].rows.map(r => r.item)))];
    for (const id of ids) {
      const group = el('details', {class: 'eval-item'}); const first = ev.suite.items.find(i => i.id === id);
      group.append(el('summary', {}, el('span', {class: 'item-id', text: id}), el('span', {class: 'item-prompt', text: (first?.prompt || '').split('\n')[0].slice(0, 110)}), ...names.map(n => {const row = report.models[n].rows.find(r => r.item === id && r.run === 0); return el('span', {class: 'pill ' + (row ? (row.ok ? 'good' : 'bad') : ''), text: row ? LABELS[row.label] + (row.review ? ' ?' : '') : '–'});})));
      for (const n of names) for (const row of report.models[n].rows.filter(r => r.item === id)) {
        const select = el('select', {'aria-label': 'Verdict for ' + n + ' on ' + id}, ...Object.keys(LABELS).filter(l => l !== 'empty').map(l => el('option', {value: l, text: LABELS[l]})));
        select.value = row.label === 'empty' ? 'wrong' : row.label;
        select.addEventListener('change', () => {ev.overrides[row.key] = select.value; computeReport();});
        group.append(el('div', {class: 'eval-answer'}, el('div', {class: 'answer-head'}, el('strong', {text: n + (row.run ? ' · run ' + (row.run + 1) : '')}), select), el('pre', {text: row.answer || '(no answer)'})));
      }
      details.append(group);
    }
    root.append(details, el('div', {class: 'eval-actions'}, el('button', {class: 'text-button', id: 'eval-json', text: 'Download JSON'}), el('button', {class: 'text-button', id: 'eval-csv', text: 'Download CSV'})));
    $('eval-json').addEventListener('click', () => download('parallel-evaluation.json', JSON.stringify({app: 'Parallel', suite: ev.suiteId, exportedAt: new Date().toISOString(), records: ev.records, overrides: ev.overrides, report: ev.report}, null, 2), 'application/json'));
    $('eval-csv').addEventListener('click', () => download('parallel-evaluation.csv', toCsv(report), 'text/csv'));
  }
  function toCsv(report) {
    const rows = [['model', 'item', 'run', 'category', 'label', 'ok', 'review', 'ttft_ms', 'total_ms', 'tokens', 'tokens_per_second']];
    for (const [model, data] of Object.entries(report.models)) for (const r of data.rows) rows.push([model, r.item, r.run, r.category, r.label, r.ok, r.review, r.metrics.ttftMs ?? '', r.metrics.totalMs ?? '', r.metrics.tokens ?? '', r.metrics.tokensPerSecond ?? '']);
    // A leading = + - @ would be interpreted as a formula by spreadsheet programs; prefix such cells with a quote.
    return rows.map(row => row.map(cell => {let s = String(cell); if (/^[=+\-@]/.test(s)) s = "'" + s; return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;}).join(',')).join('\n') + '\n';
  }
  function download(name, text, type) {
    const url = URL.createObjectURL(new Blob([text], {type})); const link = el('a', {href: url, download: name}); link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  async function importResults(event) {
    const file = event.target.files[0]; event.target.value = ''; if (!file) return;
    try {
      const data = JSON.parse(await file.text());
      if (typeof data.suite !== 'string' || !Array.isArray(data.records)) throw new Error('This file has no suite and records.');
      ev.suite = await (await fetch('/api/eval/suite?id=' + encodeURIComponent(data.suite))).json(); if (!ev.suite.items) throw new Error('Unknown suite.');
      ev.suiteId = data.suite; ev.records = data.records; ev.overrides = data.overrides && typeof data.overrides === 'object' ? data.overrides : {};
      await computeReport();
    } catch (error) {$('eval-report').replaceChildren(el('p', {class: 'eval-error', text: 'Could not open the file: ' + error.message}));}
  }

  $('tab-compare').addEventListener('click', () => showView('compare'));
  $('tab-evaluate').addEventListener('click', () => showView('evaluate'));
  $('eval-start').addEventListener('click', start);
  $('eval-import').addEventListener('change', importResults);
  loadSuites();
})();
