'use strict';

const $ = id => document.getElementById(id);
const STORAGE = 'parallel.workspace.v1';
const defaults = {provider: 'ollama', system: 'You are a helpful assistant.', temperature: 0.7, think: ''};
const state = {
    settings: {...defaults},
    sessions: [],
    active: null,
    models: [],
    controllers: new Map(),
    loading: false,
    config: {},
    storageWarning: false
};
const panelNodes = new Map();
let toastTimer;
const escapeHTML = text => String(text).replace(/[&<>"']/g, c => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
}[c]));


function inline(text) {
    return text.split(/(`[^`]+`)/g).map(part => {
        if (part.startsWith('`') && part.endsWith('`')) return '<code>' + escapeHTML(part.slice(1, -1)) + '</code>';
        return escapeHTML(part).replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\*([^*\n]+)\*/g, '<em>$1</em>');
    }).join('');
}

function markdown(text) {
    return text.split(/(```[^\n]{0,40}\n[\s\S]*?(?:```|$))/g).map(part => {
        if (part.startsWith('```')) {
            const code = part.replace(/^```[^\n]*\n/, '').replace(/```$/, '');
            return '<pre><code>' + escapeHTML(code) + '</code></pre>';
        }
        let output = '', paragraph = [], list = null;
        const flush = () => {
            if (paragraph.length) {
                output += '<p>' + paragraph.join('<br>') + '</p>';
                paragraph = [];
            }
        };
        const close = () => {
            if (list) {
                output += '</' + list + '>';
                list = null;
            }
        };
        for (const line of part.split('\n')) {
            if (!line.trim()) {
                flush();
                close();
                continue;
            }
            if (/^#{1,6} /.test(line)) {
                flush();
                close();
                output += '<h3>' + inline(line.replace(/^#{1,6} /, '')) + '</h3>';
                continue;
            }
            const item = line.match(/^\s*(?:([-*])|\d+\.)\s+(.*)$/);
            if (item) {
                flush();
                const kind = item[1] ? 'ul' : 'ol';
                if (list !== kind) {
                    close();
                    list = kind;
                    output += '<' + kind + '>';
                }
                output += '<li>' + inline(item[2]) + '</li>';
                continue;
            }
            close();
            if (line.startsWith('> ')) {
                flush();
                output += '<blockquote>' + inline(line.slice(2)) + '</blockquote>';
            } else paragraph.push(inline(line));
        }
        flush();
        close();
        return output;
    }).join('');
}

function toast(text) {
    $('toast').textContent = text;
    $('toast').hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        $('toast').hidden = true;
    }, 4200);
}

function session() {
    return state.sessions.find(s => s.id === state.active);
}

function busy() {
    return state.controllers.size > 0;
}

function persist() {
    try {
        localStorage.setItem(STORAGE, JSON.stringify({
            settings: state.settings,
            sessions: state.sessions,
            active: state.active
        }));
    } catch {
        if (!state.storageWarning) {
            state.storageWarning = true;
            toast('Browser storage is full or unavailable. Export this chat to keep it.');
        }
    }
}

function readSaved() {
    try {
        const saved = JSON.parse(localStorage.getItem(STORAGE) || '{}');
        if (saved.settings && ['ollama', 'groq', 'demo'].includes(saved.settings.provider)) {
            state.settings = {...defaults, ...saved.settings};
            if (typeof state.settings.system !== 'string') state.settings.system = defaults.system;
            if (!Number.isFinite(state.settings.temperature) || state.settings.temperature < 0 || state.settings.temperature > 2) state.settings.temperature = 0.7;
            if (!['', 'off', 'low', 'medium', 'high'].includes(state.settings.think)) state.settings.think = '';
        }
        if (Array.isArray(saved.sessions)) {
            state.sessions = saved.sessions.filter(s => typeof s.id === 'string' && typeof s.title === 'string' && ['ollama', 'groq', 'demo'].includes(s.provider) && Array.isArray(s.selected) && s.selected.length <= 3 && s.selected.every(m => typeof m === 'string') && s.threads && Object.values(s.threads).every(t => Array.isArray(t) && t.every(m => m && ['user', 'assistant'].includes(m.role) && typeof m.content === 'string'))).slice(0, 50);
            for (const s of state.sessions) for (const thread of Object.values(s.threads)) for (const m of thread) if (m.status === 'streaming') m.status = 'stopped';
        }
        state.active = saved.active;
    } catch {
        toast('Saved workspace could not be loaded. Starting a new one.');
    }
}

function makeSession() {
    const previous = session();
    const retained = previous?.provider === state.settings.provider ? previous.selected.filter(id => state.models.some(m => m.id === id)) : [];
    const selected = retained.length ? retained : state.models.slice(0, 3).map(m => m.id);
    const created = {
        id: crypto.randomUUID(),
        title: 'New comparison',
        provider: state.settings.provider,
        selected,
        threads: {},
        created: new Date().toISOString()
    };
    state.sessions.unshift(created);
    state.sessions = state.sessions.slice(0, 50);
    state.active = created.id;
    return created;
}

function newChat() {
    if (busy()) return toast('Stop the current responses before starting a new comparison.');
    if (!session() || Object.keys(session().threads).some(m => session().threads[m].length)) makeSession();
    $('prompt').value = '';
    $('sidebar').classList.remove('open');
    renderAll();
    persist();
    $('prompt').focus();
}

function renderHistory() {
    const history = $('history');
    history.replaceChildren();
    const chats = state.sessions.filter(s => Object.values(s.threads).some(t => t.length));
    if (!chats.length) {
        history.innerHTML = '<p class="history-empty">Your comparisons will<br>appear here.</p>';
        return;
    }
    for (const s of chats) {
        const row = document.createElement('div');
        row.className = 'history-row' + (s.id === state.active ? ' active' : '');
        const button = document.createElement('button');
        button.className = 'history-title';
        button.textContent = s.title;
        button.title = s.title;
        button.addEventListener('click', async () => {
            if (busy() || state.loading) return toast('Wait for the current connection or response to finish before switching chats.');
            state.active = s.id;
            state.settings.provider = s.provider;
            $('sidebar').classList.remove('open');
            $('prompt').value = '';
            renderAll();
            await loadModels();
            persist();
        });
        const remove = document.createElement('button');
        remove.className = 'history-delete';
        remove.textContent = '×';
        remove.setAttribute('aria-label', 'Delete ' + s.title);
        remove.addEventListener('click', () => {
            if (busy()) return toast('Stop the responses before deleting a chat.');
            if (!confirm('Delete this comparison from this browser?')) return;
            state.sessions = state.sessions.filter(item => item.id !== s.id);
            if (state.active === s.id) makeSession();
            renderAll();
            persist();
        });
        row.append(button, remove);
        history.append(row);
    }
}

function modelLabel(model) {
    return model.replace(/^demo\//, '').replace(/:latest$/, '');
}

function monogram(model) {
    return model.startsWith('demo/') ? {
        concise: '01',
        detailed: '02',
        practical: '03'
    }[model.slice(5)] || 'D' : modelLabel(model).slice(0, 2).toUpperCase();
}

function providerLabel(provider) {
    return {ollama: 'Ollama · local', groq: 'Groq · cloud', demo: 'Simulated demo'}[provider];
}

function renderModels() {
    const selected = session()?.selected || [];
    $('model-count').textContent = `${selected.length} / 3`;
    const options = $('model-options');
    options.replaceChildren();
    const query = $('model-search').value.toLowerCase();
    const models = [...state.models];
    for (const id of selected) if (!models.some(m => m.id === id)) models.push({id, unavailable: true});
    for (const model of models.filter(m => m.id.toLowerCase().includes(query))) {
        const label = document.createElement('label');
        label.className = 'model-option';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = selected.includes(model.id);
        checkbox.disabled = busy() || (model.unavailable && !checkbox.checked) || (!checkbox.checked && selected.length === 3);
        checkbox.addEventListener('change', () => {
            if (busy()) return;
            if (!checkbox.checked && session().selected.length === 1 && !model.unavailable) {
                checkbox.checked = true;
                return toast('Keep at least one model selected.');
            }
            session().selected = checkbox.checked ? [...session().selected, model.id].slice(0, 3) : session().selected.filter(id => id !== model.id);
            renderModels();
            renderPanels();
            updateControls();
            persist();
        });
        const title = document.createElement('span');
        title.textContent = model.id;
        const size = document.createElement('small');
        size.textContent = model.unavailable ? 'unavailable' : model.size ? (model.size / 1e9).toFixed(1) + ' GB' : '';
        label.append(checkbox, title, size);
        options.append(label);
    }
    if (!options.childElementCount) options.innerHTML = '<p class="picker-note">' + (state.loading ? 'Connecting…' : models.length ? 'No matching models.' : 'No models found. Check the setup instructions in the workspace.') + '</p>';
}

function renderPanels() {
    const container = $('panels'), current = session();
    container.replaceChildren();
    panelNodes.clear();
    container.className = 'panels count-' + current.selected.length;
    if (!current.selected.length) {
        container.innerHTML = '<div class="setup-empty"><div class="empty-symbol">Ⅲ</div><h2>Connect your first models</h2><p>' + (current.provider === 'ollama' ? 'Start Ollama and install the models you want to compare. Refresh the list, then choose one to three models.' : current.provider === 'groq' ? 'Set GROQ_API_KEY in your terminal, restart the app, then refresh the model list. Your prompts will be sent to Groq.' : 'Refresh the model list to load the simulated demo models.') + '</p>' + (current.provider === 'ollama' ? '<code>ollama serve\nollama pull &lt;model-name&gt;</code>' : '') + '<button class="primary-button" id="setup-refresh">Refresh model list</button></div>';
        $('setup-refresh').addEventListener('click', loadModels);
        return;
    }
    current.selected.forEach((model, index) => {
        const panel = document.createElement('article');
        panel.className = 'chat-panel';
        panel.dataset.model = model;
        const heading = document.createElement('div');
        heading.className = 'panel-heading';
        heading.innerHTML = `<div class="model-monogram">${escapeHTML(monogram(model))}</div><div><div class="panel-title">${escapeHTML(modelLabel(model))}</div><div class="panel-subtitle">${current.provider === 'demo' ? 'SIMULATED MODEL' : current.provider === 'ollama' ? 'LOCAL MODEL' : 'CLOUD MODEL'} / 0${index + 1}</div></div><div class="panel-actions"><button class="icon-button clear-panel" title="Clear this model’s conversation" aria-label="Clear ${escapeHTML(model)} conversation">↺</button></div>`;
        heading.querySelector('.clear-panel').addEventListener('click', () => {
            if (busy()) return toast('Stop the current responses before clearing a conversation.');
            if ((current.threads[model] || []).length && confirm('Clear only this model’s conversation?')) {
                current.threads[model] = [];
                renderPanels();
                renderHistory();
                persist();
            }
        });
        const messages = document.createElement('div');
        messages.className = 'messages';
        messages.setAttribute('aria-label', model + ' chat');
        const thread = current.threads[model] || [];
        if (!thread.length) messages.innerHTML = '<div class="panel-empty"><div class="empty-symbol">↗</div><h3>A fresh perspective</h3><p>Send a prompt below to start<br>this conversation.</p></div>';
        thread.forEach((m, i) => messages.append(messageNode(m, model, i)));
        const footer = document.createElement('div');
        footer.className = 'panel-footer';
        footer.innerHTML = '<span class="panel-status"><span class="status-dot"></span><span class="status-text">Ready</span></span><span class="panel-metrics">Independent history</span>';
        panel.append(heading, messages, footer);
        container.append(panel);
        panelNodes.set(model, {panel, messages, footer});
        const last = thread.at(-1);
        if (last?.role === 'assistant') updateStatus(model, last);
        messages.scrollTop = messages.scrollHeight;
        messages.addEventListener('scroll', () => syncScroll(messages));
    });
}

let syncing = false;

function syncScroll(source) {
    if (!$('sync-scroll').checked || syncing) return;
    syncing = true;
    const ratio = source.scrollTop / Math.max(1, source.scrollHeight - source.clientHeight);
    for (const {messages} of panelNodes.values()) if (messages !== source) messages.scrollTop = ratio * Math.max(0, messages.scrollHeight - messages.clientHeight);
    requestAnimationFrame(() => {
        syncing = false;
    });
}

function messageNode(message, model, index) {
    const div = document.createElement('div');
    div.className = 'message ' + message.role;
    div.dataset.index = index;
    const role = document.createElement('div');
    role.className = 'message-role';
    const name = document.createElement('span');
    name.textContent = message.role === 'user' ? 'YOU' : 'RESPONSE';
    role.append(name);
    if (message.role === 'assistant') {
        const copy = document.createElement('button');
        copy.textContent = 'Copy';
        copy.setAttribute('aria-label', 'Copy ' + model + ' response');
        copy.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(message.content);
                toast('Response copied.');
            } catch {
                toast('Could not copy. Select the response text to copy it.');
            }
        });
        role.append(copy);
    }
    const content = document.createElement('div');
    content.className = 'message-content';
    if (message.role === 'user') content.textContent = message.content; else paintContent(content, message);
    div.append(role, content);
    if (message.role === 'assistant') appendMessageState(div, message, model, index);
    return div;
}

function paintContent(content, message) {
    const reasoning = message.thinking ? '<details class="reasoning"' + (message.content ? '' : ' open') + '><summary>Reasoning · ' + message.thinking.length.toLocaleString('en-US') + ' characters</summary><pre>' + escapeHTML(message.thinking.slice(-6000)) + '</pre></details>' : '';
    if (!message.content && message.status === 'streaming') content.innerHTML = reasoning + '<span class="pending">' + (message.thinking ? 'Reasoning' : 'Waiting for response') + '</span>';
    else content.innerHTML = reasoning + markdown(message.content);
}

function appendMessageState(node, message, model, index) {
    if (message.error) {
        const error = document.createElement('div');
        error.className = 'message-error';
        error.textContent = message.error;
        node.append(error);
        if (index === session().threads[model].length - 1) {
            const retry = document.createElement('button');
            retry.className = 'retry-button';
            retry.textContent = 'Retry this model';
            retry.disabled = busy();
            retry.addEventListener('click', () => retryModel(model));
            node.append(retry);
        }
    } else if (message.status === 'stopped') {
        const label = document.createElement('div');
        label.className = 'incomplete-label';
        label.textContent = 'Stopped · incomplete response';
        node.append(label);
    } else if (message.reason === 'length') {
        const label = document.createElement('div');
        label.className = 'incomplete-label';
        label.textContent = 'Output limit reached';
        node.append(label);
    }
}

function updateStatus(model, message) {
    const nodes = panelNodes.get(model);
    if (!nodes) return;
    const status = nodes.footer.querySelector('.panel-status');
    status.className = 'panel-status ' + message.status;
    status.querySelector('.status-text').textContent = {
        streaming: 'Generating',
        complete: 'Complete',
        stopped: 'Stopped',
        error: 'Failed'
    }[message.status] || 'Ready';
    const speed = message.stats?.tokensPerSecond;
    nodes.footer.querySelector('.panel-metrics').textContent = message.status === 'streaming' ? 'Streaming response' : [message.elapsed ? message.elapsed.toFixed(1) + ' s' : '', message.firstMs ? 'first ' + (message.firstMs / 1000).toFixed(1) + ' s' : '', message.tokens ? message.tokens + ' tokens' : '', speed ? speed.toFixed(1) + ' tok/s' : ''].filter(Boolean).join(' · ') || 'Independent history';
}

function updateAssistant(model, message, index) {
    const nodes = panelNodes.get(model);
    if (!nodes) return;
    const nearBottom = nodes.messages.scrollHeight - nodes.messages.scrollTop - nodes.messages.clientHeight < 80;
    const node = nodes.messages.querySelector(`[data-index="${index}"]`);
    if (node) {
        paintContent(node.querySelector('.message-content'), message);
        node.querySelectorAll('.message-error,.retry-button,.incomplete-label').forEach(el => el.remove());
        appendMessageState(node, message, model, index);
    }
    updateStatus(model, message);
    if (nearBottom) nodes.messages.scrollTop = nodes.messages.scrollHeight;
}

function renderAll() {
    const current = session();
    if (!current) return;
    $('conversation-title').textContent = current.title;
    $('provider-label').textContent = providerLabel(current.provider);
    $('demo-notice').hidden = current.provider !== 'demo';
    $('privacy-note').textContent = current.provider === 'groq' ? 'Prompts are sent to Groq · history saved in this browser' : 'Conversations saved in this browser';
    renderHistory();
    renderModels();
    renderPanels();
    updateControls();
}

function updateControls() {
    const running = busy();
    const selected = session()?.selected || [];
    $('send-button').classList.toggle('stop', running);
    $('send-button').innerHTML = running ? 'Stop responses <span aria-hidden="true">■</span>' : 'Send to models <span aria-hidden="true">↑</span>';
    $('send-button').disabled = !running && (!selected.length || !$('prompt').value.trim() || state.loading || selected.some(id => !state.models.some(m => m.id === id)));
    $('new-chat').disabled = running;
    $('settings-button').disabled = running || state.loading;
    $('refresh-models').disabled = running || state.loading;
    document.querySelectorAll('.clear-panel,.retry-button').forEach(button => {
        button.disabled = running;
    });
}

async function loadModels() {
    if (busy() || state.loading) return;
    state.loading = true;
    state.models = [];
    $('connection-notice').hidden = true;
    updateControls();
    renderModels();
    try {
        const response = await fetch('/api/models?provider=' + encodeURIComponent(session().provider), {signal: AbortSignal.timeout(15000)});
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Could not load models.');
        state.models = data.models;
        $('provider-badge').classList.remove('error');
        if (!session().selected.length) session().selected = state.models.slice(0, 3).map(m => m.id);
        if (!state.models.length) showNotice('No models found. Install a model in Ollama, or choose another provider in Settings.');
        else if (session().selected.some(id => !state.models.some(m => m.id === id))) showNotice('Some selected models are unavailable. Open Models and choose installed models, or start a new comparison.');
    } catch (error) {
        showNotice(error.name === 'TimeoutError' ? 'Connecting took too long. Check that your model provider is running.' : error.message || 'Could not connect to the server.');
    } finally {
        state.loading = false;
        renderAll();
        persist();
    }
}

function showNotice(message) {
    $('connection-notice').textContent = message;
    $('connection-notice').hidden = false;
    $('provider-badge').classList.add('error');
    const button = document.createElement('button');
    button.textContent = 'Refresh';
    button.addEventListener('click', loadModels);
    $('connection-notice').append(button);
}

// Send only this model's completed turns, plus the current prompt. Failed or
// stopped turns remain visible but don't become misleading model context.
function requestMessages(thread, currentIndex) {
    const messages = [];
    if (state.settings.system.trim()) messages.push({role: 'system', content: state.settings.system.trim()});
    for (let i = 0; i < currentIndex - 1; i++) {
        const user = thread[i], answer = thread[i + 1];
        if (user.role === 'user' && answer?.role === 'assistant' && answer.status === 'complete') {
            messages.push({role: 'user', content: user.content}, {role: 'assistant', content: answer.content});
            i++;
        }
    }
    messages.push({role: 'user', content: thread[currentIndex - 1].content});
    return messages;
}

async function streamModel(model, message, index) {
    const controller = new AbortController();
    state.controllers.set(model, controller);
    const current = session(), start = performance.now();
    let gotDone = false, frame = null;
    const paint = () => {
        frame = null;
        updateAssistant(model, message, index);
    };
    const queuePaint = () => {
        if (frame === null) frame = requestAnimationFrame(paint);
    };
    updateControls();
    renderModels();
    try {
        const response = await fetch('/api/chat', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            signal: controller.signal,
            body: JSON.stringify({
                provider: current.provider,
                model,
                messages: requestMessages(current.threads[model], index),
                temperature: state.settings.temperature, ...thinkOption()
            })
        });
        if (!response.ok) {
            const data = await response.json();
            throw new Error(data.error || 'The request failed.');
        }
        const reader = response.body.getReader(), decoder = new TextDecoder();
        let buffer = '';

        function consume(line) {
            if (!line.trim()) return;
            const event = JSON.parse(line);
            if (event.type === 'error') throw new Error(event.message);
            if ((event.type === 'delta' || event.type === 'thinking') && !message.firstMs) message.firstMs = performance.now() - start;
            if (event.type === 'thinking') {
                message.thinking = ((message.thinking || '') + event.text).slice(-60000);
                queuePaint();
            }
            if (event.type === 'delta') {
                message.content += event.text;
                queuePaint();
            }
            if (event.type === 'done') {
                gotDone = true;
                message.tokens = event.tokens;
                message.reason = event.reason;
                message.stats = event.stats;
            }
        }

        while (true) {
            const {value, done} = await reader.read();
            if (done) {
                buffer += decoder.decode();
                if (buffer.trim()) consume(buffer);
                break;
            }
            buffer += decoder.decode(value, {stream: true});
            let newline;
            while ((newline = buffer.indexOf('\n')) !== -1) {
                const line = buffer.slice(0, newline);
                buffer = buffer.slice(newline + 1);
                consume(line);
            }
        }
        if (!gotDone) throw new Error('The stream ended early. Retry this model.');
        message.status = 'complete';
    } catch (error) {
        if (controller.signal.aborted) message.status = 'stopped';
        else {
            message.status = 'error';
            message.error = error.message || 'Could not reach the server.';
        }
        controller.abort();
    } finally {
        if (frame !== null) cancelAnimationFrame(frame);
        message.elapsed = (performance.now() - start) / 1000;
        state.controllers.delete(model);
        updateAssistant(model, message, index);
        updateControls();
        renderModels();
        persist();
        if (!busy()) document.querySelectorAll('.retry-button').forEach(button => {
            button.disabled = false;
        });
    }
}

async function sendPrompt() {
    if (busy()) {
        for (const controller of state.controllers.values()) controller.abort();
        return;
    }
    if ($('send-button').disabled) return;
    const prompt = $('prompt').value.trim(), current = session();
    if (!prompt) return;
    if (current.selected.some(model => (current.threads[model] || []).length >= 396)) return toast('This comparison is full. Start a new comparison to continue.');
    $('model-picker').hidden = true;
    $('model-picker-button').setAttribute('aria-expanded', 'false');
    if (!Object.values(current.threads).some(t => t.length)) current.title = prompt.slice(0, 48) + (prompt.length > 48 ? '…' : '');
    const requests = current.selected.map(model => {
        const thread = current.threads[model] ||= [];
        thread.push({role: 'user', content: prompt});
        const answer = {role: 'assistant', content: '', status: 'streaming'};
        thread.push(answer);
        return {model, answer, index: thread.length - 1};
    });
    $('prompt').value = '';
    renderAll();
    persist();
    // Every fetch starts immediately; Promise.allSettled isolates model failures.
    await Promise.allSettled(requests.map(({model, answer, index}) => streamModel(model, answer, index)));
    updateControls();
    $('prompt').focus();
}

async function retryModel(model) {
    if (busy()) return;
    const thread = session().threads[model], message = thread.at(-1);
    if (message?.role !== 'assistant' || !message.error) return;
    message.content = '';
    message.status = 'streaming';
    delete message.error;
    delete message.tokens;
    delete message.elapsed;
    delete message.reason;
    delete message.thinking;
    delete message.stats;
    delete message.firstMs;
    updateAssistant(model, message, thread.length - 1);
    persist();
    await streamModel(model, message, thread.length - 1);
}

// Maps the 'Reasoning' setting to the Ollama `think` option; the default sends nothing.
function thinkOption(value = state.settings.think) {
    return value === '' ? {} : {think: value === 'off' ? false : value};
}

function openSettings() {
    if (busy() || state.loading) return toast('Wait for the current connection or response to finish before changing settings.');
    $('provider').value = state.settings.provider;
    $('system-prompt').value = state.settings.system;
    $('temperature').value = state.settings.temperature;
    $('temperature-value').textContent = state.settings.temperature.toFixed(1);
    $('think').value = state.settings.think;
    providerHelp();
    $('settings-dialog').showModal();
}

function providerHelp() {
    $('provider-help').textContent = {
        ollama: 'Runs models on your computer. Start Ollama and install at least one model. Actual parallel generation depends on your hardware and Ollama configuration.',
        groq: state.config.groqConfigured ? 'API key is configured on the server. Prompts and model conversation histories are sent to Groq.' : 'Set GROQ_API_KEY in your terminal, then restart the app. Prompts are sent to Groq; your key stays on the server.',
        demo: 'Simulated replies for testing the interface. No model is called.'
    }[$('provider').value];
}

function exportChat() {
    const current = session();
    const data = {
        app: 'Parallel',
        exportedAt: new Date().toISOString(),
        comparison: current,
        instructions: state.settings.system,
        temperature: state.settings.temperature
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'parallel-' + current.id.slice(0, 8) + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function init() {
    readSaved();
    try {
        const response = await fetch('/api/config');
        if (!response.ok) throw new Error('Server unavailable');
        state.config = await response.json();
        if (state.config.demo) {
            const option = document.createElement('option');
            option.value = 'demo';
            option.textContent = 'Demo — simulated replies';
            $('provider').append(option);
        } else {
            state.sessions = state.sessions.filter(s => s.provider !== 'demo');
            if (state.settings.provider === 'demo') state.settings.provider = 'ollama';
        }
        if (!state.sessions.length) state.settings.provider = state.config.defaultProvider;
        if (!session()) makeSession(); else state.settings.provider = session().provider;
        renderAll();
        await loadModels();
    } catch {
        if (!session()) makeSession();
        renderAll();
        showNotice('Cannot connect to the app server. Restart it and reload this page.');
    }
}

$('prompt').addEventListener('input', updateControls);
$('prompt').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!busy()) sendPrompt();
    }
});
$('send-button').addEventListener('click', sendPrompt);
$('new-chat').addEventListener('click', newChat);
$('model-picker-button').addEventListener('click', () => {
    $('model-picker').hidden = !$('model-picker').hidden;
    $('model-picker-button').setAttribute('aria-expanded', String(!$('model-picker').hidden));
    if (!$('model-picker').hidden) $('model-search').focus();
});
$('model-search').addEventListener('input', renderModels);
$('refresh-models').addEventListener('click', loadModels);
document.addEventListener('click', event => {
    if (!event.target.closest('.model-picker-wrap')) {
        $('model-picker').hidden = true;
        $('model-picker-button').setAttribute('aria-expanded', 'false');
    }
    if ($('sidebar').classList.contains('open') && !event.target.closest('.sidebar') && !event.target.closest('#menu-button')) $('sidebar').classList.remove('open');
});
document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
        $('model-picker').hidden = true;
        $('model-picker-button').setAttribute('aria-expanded', 'false');
        $('sidebar').classList.remove('open');
    }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        newChat();
    }
});
$('settings-button').addEventListener('click', openSettings);
$('close-settings').addEventListener('click', () => $('settings-dialog').close());
$('provider').addEventListener('change', providerHelp);
$('temperature').addEventListener('input', () => {
    $('temperature-value').textContent = Number($('temperature').value).toFixed(1);
});
$('settings-form').addEventListener('submit', async event => {
    event.preventDefault();
    const changed = state.settings.provider !== $('provider').value;
    state.settings = {
        provider: $('provider').value,
        system: $('system-prompt').value,
        temperature: Number($('temperature').value),
        think: $('think').value
    };
    if (changed) {
        state.models = [];
        makeSession();
        $('prompt').value = '';
    }
    $('settings-dialog').close();
    persist();
    renderAll();
    if (changed) await loadModels();
    toast('Settings saved.');
});
$('clear-history').addEventListener('click', () => {
    if (busy()) return;
    if (!confirm('Delete all saved comparisons from this browser? This cannot be undone.')) return;
    state.sessions = [];
    state.active = null;
    makeSession();
    persist();
    renderAll();
    $('settings-dialog').close();
    toast('Saved comparisons deleted.');
});
$('export-button').addEventListener('click', exportChat);
$('menu-button').addEventListener('click', () => $('sidebar').classList.toggle('open'));
init();
