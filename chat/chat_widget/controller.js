// Widget of the operator chat (chat_server.py), two tabs:
//   Chat       the LLM reads the DT to answer (category 2); asked to create a DT, with the documents attached with the
//              clip, it starts the agent of phase 1 (category 1): its steps and questions appear in the conversation;
//   Documents  the collections of PDFs: the five Dobot documents, and those attached in the chat.
// The DT read by the chat (and by the "Dobot arm state" widget) is chosen in the header.
self.onInit = function () {
    var root = self.ctx.$container[0];
    root.style.height = '100%';
    root.style.overflow = 'hidden';
    var box = root.querySelector('.dtc');
    var settings = self.ctx.settings || {};
    var url = (settings.serverUrl || 'http://localhost:8765').replace(/\/$/, '');
    var msgs = root.querySelector('.dtc-msgs');
    var input = root.querySelector('.dtc-input');
    var send = root.querySelector('.dtc-send');
    var stopQ = root.querySelector('.dtc-stop-q');
    stopQ.addEventListener('click', function () {   // 2 Dec: stop the question being answered
        stopQ.disabled = true;
        postJ('/ask/stop').catch(function () {});
    });
    var status = root.querySelector('.dtc-state');
    var statusTxt = root.querySelector('.dtc-state-txt');
    var modelSelect = root.querySelector('.dtc-model');
    var fastChk = root.querySelector('.dtc-chk-fast');
    var selDevice = root.querySelector('.dtc-device');
    var history = [];   // questions and answers of this conversation, sent back to the model (last 4)
    var busy = false, timers = [], building = false;
    var ICONA = '<svg viewBox="0 0 24 24"><path d="M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-8l-4 3v-3H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>';
    var examples = [['📍', 'What is the last recorded position of the arm?'],
                  ['🚨', 'Are there active alarms now?'],
                  ['📐', 'What is the range of motion of joint 4?'],
                  ['📏', 'How many degrees are left before joint 2 reaches its maximum limit?'],
                  ['🧩', 'I want to create a new DT of the Dobot Magician arm of the laboratory']];
    function $(sel) { return root.querySelector(sel); }
    function readPref(k) { try { return localStorage.getItem('dobot_chat_' + k); } catch (e) { return null; } }
    function writePref(k, v) { try { localStorage.setItem('dobot_chat_' + k, v); } catch (e) {} }
    function getJ(path) { return fetch(url + path).then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); }); }
    function postJ(path, body) {
        return fetch(url + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
            .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.status); return j; }); });
    }

    function esc(s) {
        return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }
    function inline(s) {
        return s.replace(/`([^`]+)`/g, '<code>$1</code>')
                .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
                .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>');
    }
    function cells(l) { return l.replace(/^\s*\|/, '').replace(/\|\s*$/, '').split('|').map(function (c) { return c.trim(); }); }
    // small Markdown subset: headings, bullet and numbered lists, quotes, tables, paragraphs
    function md(text) {
        var lines = esc(text).split('\n'), out = [], list = null, para = [], i;
        function flushPara() { if (para.length) { out.push('<p>' + inline(para.join('<br>')) + '</p>'); para = []; } }
        function flushList() { if (list) { out.push('</' + list + '>'); list = null; } }
        for (i = 0; i < lines.length; i++) {
            var l = lines[i], m;
            if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
                flushPara(); flushList();
                var t = '<table><tr>' + cells(l).map(function (c) { return '<th>' + inline(c) + '</th>'; }).join('') + '</tr>';
                i += 2;
                while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
                    t += '<tr>' + cells(lines[i]).map(function (c) { return '<td>' + inline(c) + '</td>'; }).join('') + '</tr>';
                    i++;
                }
                out.push(t + '</table>'); i--; continue;
            }
            if (/^\s*$/.test(l)) { flushPara(); flushList(); continue; }
            if ((m = l.match(/^#{1,6}\s+(.*)/))) { flushPara(); flushList(); out.push('<h4>' + inline(m[1]) + '</h4>'); continue; }
            if ((m = l.match(/^\s*[-*]\s+(.*)/))) { flushPara(); if (list !== 'ul') { flushList(); out.push('<ul>'); list = 'ul'; } out.push('<li>' + inline(m[1]) + '</li>'); continue; }
            if ((m = l.match(/^\s*(\d+)[.)]\s+(.*)/))) { flushPara(); if (list !== 'ol') { flushList(); out.push('<ol start="' + m[1] + '">'); list = 'ol'; } out.push('<li>' + inline(m[2]) + '</li>'); continue; }
            if ((m = l.match(/^&gt;\s?(.*)/))) { flushPara(); flushList(); out.push('<blockquote>' + inline(m[1]) + '</blockquote>'); continue; }
            flushList(); para.push(l);
        }
        flushPara(); flushList();
        return out.join('');
    }
    function scrollDown() { msgs.scrollTop = msgs.scrollHeight; }
    function row(who, html) {
        var r = document.createElement('div');
        r.className = 'dtc-row ' + who;
        // the operator's messages carry their time (the answers have it in their footer)
        var nowStr = who === 'user' ? '<div class="dtc-time-u">' + new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) + '</div>' : '';
        r.innerHTML = (who === 'llm' ? '<div class="dtc-avatar">' + ICONA + '</div>' : '') + '<div class="dtc-msg ' + who + '">' + html + nowStr + '</div>';
        msgs.appendChild(r);
        box.classList.add('dtc-started');
        scrollDown();
        return r.querySelector('.dtc-msg');
    }
    function setStatus(cls, txt) { status.className = 'dtc-state ' + cls; statusTxt.textContent = txt; }
    function autosize() {   // the text box grows with the question, up to a few lines
        input.style.height = 'auto';
        input.style.height = Math.min(input.scrollHeight, 140) + 'px';
    }
    function tools(calls) {
        return '<ol>' + calls.map(function (c) {
            var args = Object.keys(c.args || {}).map(function (k) { return k + '=' + JSON.stringify(c.args[k]); }).join(', ');
            return '<li><span class="' + (c.ok ? 'ok">✓' : 'ko">✗') + '</span> <span class="name">' + esc(c.tool) + '</span>(' + esc(args) + ')</li>';
        }).join('') + '</ol>';
    }
    function ask(q) {
        q = (q || '').trim();
        if (buildState === 'waiting') { if (q) answerBuild(q); return; }
        if (building) { row('llm', 'I am still building the DT: wait for it to finish, then we go back to the questions.'); return; }
        if (busy) return;
        if (pending.length) {
            if (!q) q = 'I am attaching some documents.';
            var names = pending.map(function (f) { return f.name; });
            row('user', esc(q) + '<div class="dtc-attachments-msg">' + names.map(function (n) { return '📄 ' + esc(n); }).join('<br>') + '</div>');
            input.value = ''; autosize(); busy = true; send.disabled = true;
            var note = row('llm', '');
            uploadAttachments(note).then(function (done) {
                note.innerHTML = '<div class="dtc-card-s">Documents uploaded (collection "' + esc(convCollection) + '"): ' + done.join(' · ') + '</div>';
                busy = false; sendQuestion(q, true, names);
            }).catch(function (e) { note.className += ' error'; note.textContent = 'Upload failed: ' + e.message; busy = false; send.disabled = false; });
            return;
        }
        if (!q) return;
        sendQuestion(q, false, []);
    }
    function sendQuestion(q, shown, names) {
        if (!shown) row('user', esc(q));
        input.value = ''; autosize();
        busy = true; send.disabled = true;
        stopQ.classList.remove('hidden'); send.classList.add('hidden'); stopQ.disabled = false;   // 2 Dec: Stop the answer
        var modelName = modelSelect.options[modelSelect.selectedIndex] ? modelSelect.value.split('|').slice(1).join('|') : '';
        setStatus('busy', modelName + ' is reading the DT…');
        var t0 = Date.now();
        var wait = row('llm', '');
        function waiting() {
            var s = Math.round((Date.now() - t0) / 1000);
            wait.innerHTML = '<div class="dtc-waiting"><span class="dtc-dots"><i></i><i></i><i></i></span>' +
                (s < 4 ? 'Looking for the data in the digital twin…' : 'Reading the DT and the documents… ' + s + ' s') + '</div>';
        }
        waiting();
        var timer = setInterval(waiting, 1000);
        timers.push(timer);
        fetch(url + '/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                 body: JSON.stringify({ question: q, history: history.slice(-4), fast: fastChk.checked,
                                                       backend: modelSelect.value.split('|')[0], model: modelName,
                                                       collection: convCollection, attachments: names }) })
            .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
            .then(function (res) {
                clearInterval(timer);
                if (!res.ok) { wait.className += ' error'; wait.innerHTML = esc(res.j.error || 'server error'); return; }
                var j = res.j, ch = j.calls || [];
                if (j.stopped) {   // 2 Dec: stopped by the operator
                    wait.className += ' answer-stopped';
                    wait.innerHTML = '■ Answer stopped after ' + Number(j.seconds).toLocaleString('en-GB', { maximumFractionDigits: 1 }) +
                        ' s: nothing was proposed or changed.';
                    return;
                }
                if (j.answer && j.answer.charAt(0) !== '(') history.push({ question: q, answer: j.answer });
                wait.innerHTML = md(j.answer || '(no answer)') +
                    '<div class="dtc-footer">' +
                    '<span class="dtc-chip" title="model">' + esc(j.model) + (j.fast ? ' · fast' : '') + '</span>' +
                    '<span class="dtc-chip" title="response time">' + Number(j.seconds).toLocaleString('en-GB', { maximumFractionDigits: 1 }) + ' s</span>' +
                    (ch.length ? '<button type="button" class="dtc-chip dtc-open" title="show the calls to the tools">🔧 ' + ch.length +
                                 (ch.length === 1 ? ' tool' : ' tools') + '</button>' : '<span class="dtc-chip">no tool</span>') +
                    '<button type="button" class="dtc-chip dtc-copy" title="copy the answer">Copy</button>' +
                    '<span class="dtc-chip now">' + new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) + '</span>' +
                    '</div><div class="dtc-toolcalls">' + tools(ch) + '</div>';
                var openBtn = wait.querySelector('.dtc-open');
                if (openBtn) openBtn.onclick = function () { wait.querySelector('.dtc-toolcalls').classList.toggle('open'); };
                var copyBtn = wait.querySelector('.dtc-copy');
                copyBtn.onclick = function () {
                    try {
                        navigator.clipboard.writeText(j.answer || '').then(function () {
                            copyBtn.textContent = 'Copied'; setTimeout(function () { copyBtn.textContent = 'Copy'; }, 1500);
                        });
                    } catch (e) {}
                };
                if (j.build) startCard(j.build);
                (j.actions || []).forEach(function (az) { actionCard(wait, az); });
                scrollDown();
            })
            .catch(function () {
                clearInterval(timer);
                wait.className += ' error';
                wait.innerHTML = 'I cannot reach the chat server (' + esc(url) + '). Is it on? ' +
                                 'Start it with <code>bash start.sh</code>.';
            })
            .finally(function () {
                busy = false; send.disabled = false; input.focus();
                stopQ.classList.add('hidden'); send.classList.remove('hidden');
                checkServer(); loadModels();
            });
    }



    function checkServer() {
        if (busy) return;
        getJ('/status').then(function (s) {
            building = s.build === 'running' || s.build === 'waiting';
            if (!busy) setStatus(building ? 'busy' : 'ok',
                building ? 'a DT is being built' : 'reads the DT of "' + s.device + '"');
            if (selDevice.value !== s.device && document.activeElement !== selDevice) loadDevices(s.device);
        }).catch(function () {
            if (!busy) setStatus('err', 'chat server off (' + url + ')');
        });
    }
    // models that can be chosen now (Ollama, and DwarfStar if it is running), for the questions and for the builds
    var models = [];
    function fill(sel, pref, pred) {
        var current = sel.value || pref || pred;
        sel.innerHTML = '';
        models.forEach(function (x) {
            var o = document.createElement('option');
            o.value = x.backend + '|' + x.model;
            o.textContent = (x.backend === 'ollama' ? x.model : x.label) + (o.value === pred ? ' · default' : '');
            o.title = x.label;
            sel.appendChild(o);
        });
        if (!models.length) { var o = document.createElement('option'); o.textContent = 'no model running'; sel.appendChild(o); }
        sel.value = current;
        if (!sel.value) sel.value = pred;
        if (!sel.value && sel.options.length) sel.selectedIndex = 0;
    }
    function loadModels() {
        getJ('/models').then(function (m) {
            models = m.models;
            var pred = m.default.backend + '|' + m.default.model;
            fill(modelSelect, readPref('model'), pred);
        }).catch(function () {});
    }
    function loadDevices(active) {
        getJ('/devices').then(function (d) {
            selDevice.innerHTML = '';
            d.devices.forEach(function (n) { var o = document.createElement('option'); o.value = n; o.textContent = n; selDevice.appendChild(o); });
            if (d.devices.indexOf(d.active) < 0) { var o = document.createElement('option'); o.value = d.active; o.textContent = d.active; selDevice.insertBefore(o, selDevice.firstChild); }
            selDevice.value = active || d.active;
        }).catch(function () {});
    }
    function useDevice(name) {
        return postJ('/device', { device: name }).then(function () {
            history = [];
            loadDevices(name); checkServer();
        });
    }

    // ---------------------------------------------------------------- tabs
    function openTab(name) {
        Array.prototype.forEach.call(root.querySelectorAll('.dtc-tab'), function (t) { t.classList.toggle('active', t.dataset.tab === name); });
        Array.prototype.forEach.call(root.querySelectorAll('.dtc-panel'), function (p) { p.classList.toggle('hidden', p.dataset.panel !== name); });
        if (name === 'documents') loadCollections();
        if (name === 'points') loadPoints();
        openTabName = name;
        if (name === 'steps') loadSteps();
        if (name === 'alarms') loadAlarms();
    }

    // ---------------------------------------------------------------- 2 Dec: shared by Points, Steps and Alarms
    function num(v) { return v === null || v === undefined || v === '' ? '–' : String(Math.round(Number(v) * 100) / 100); }
    function outcome(sel, textValue, kind) {      // the feedback line under the bar of a tab
        var e = root.querySelector(sel);
        if (!e) return;
        clearTimeout(e._t);
        if (!textValue) { e.classList.add('hidden'); return; }
        e.classList.remove('hidden', 'ok', 'warning', 'error', 'job');
        if (kind) e.classList.add(kind);
        e.textContent = textValue;
        if (kind !== 'error' && kind !== 'job') e._t = setTimeout(function () { e.classList.add('hidden'); }, 8000);
    }
    Array.prototype.forEach.call(root.querySelectorAll('.dtc-stop-2'), function (b) {
        b.addEventListener('click', function () {
            var sel = openTabName === 'steps' ? '.dtc-s-outcome' : '.dtc-p-outcome';
            b.disabled = true;
            postJ('/stop').then(function (r) { outcome(sel, (r.ok ? '■ Arm stopped: ' : 'Stop failed: ') + r.message, r.ok ? 'warning' : 'error'); })
                .catch(function (e) { outcome(sel, 'Stop failed: ' + e.message, 'error'); })
                .finally(function () { b.disabled = false; if (openTabName === 'steps') loadSteps(); });
        });
    });

    // ---------------------------------------------------------------- 2 Dec: gripper buttons, in the chat, Points and Steps
    var gripperBusy = false;
    function showGripper(j) {
        Array.prototype.forEach.call(root.querySelectorAll('.dtc-gripper'), function (d) {
            var g = j ? j.gripper : null, pu = j ? j.pump : null;
            d.classList.toggle('closed', g === true); d.classList.toggle('open', g === false); d.classList.toggle('unknown', g === null || g === undefined);
            d.querySelector('.dtc-gripper-s span').textContent = g === null || g === undefined ? 'gripper ?' :
                (g ? 'closed' : 'open') + (pu ? ' · pump on' : '');
            Array.prototype.forEach.call(d.querySelectorAll('button'), function (b) {
                b.disabled = gripperBusy; b.classList.toggle('current', (b.dataset.a === 'close') === (g === true) && g !== null && g !== undefined);
            });
        });
    }
    function readGripper() { return getJ('/gripper').then(showGripper).catch(function () { showGripper(null); }); }
    Array.prototype.forEach.call(root.querySelectorAll('.dtc-gripper button'), function (b) {
        b.addEventListener('click', function () {
            if (gripperBusy) return;
            gripperBusy = true; showGripper(null);
            var sel = openTabName === 'points' ? '.dtc-p-outcome' : openTabName === 'steps' ? '.dtc-s-outcome' : null;
            postJ('/gripper', { action: b.dataset.a }).then(function (r) {
                if (sel) outcome(sel, (b.dataset.a === 'open' ? 'Gripper open: ' : 'Gripper closed: ') + r.message, 'ok');
            }).catch(function (e) {
                if (sel) outcome(sel, 'Gripper: ' + e.message, 'error'); else row('llm error', 'Gripper: ' + esc(e.message));
            }).finally(function () { gripperBusy = false; setTimeout(readGripper, b.dataset.a === 'open' ? 1200 : 300); });
        });
    });
    timers.push(setInterval(function () { if (!gripperBusy && !document.hidden) readGripper(); }, 2500));
    readGripper();

    // ---------------------------------------------------------------- 1 Dec: alarm thresholds (2 Dec: new layout)
    function thresholdBar(r) {   // the range of the limits, with the alarm zones in orange
        var lo = r.min, hi = r.max;
        if (lo === null || lo === undefined || hi === null || hi === undefined || Number(hi) <= Number(lo)) return '';
        lo = Number(lo); hi = Number(hi);
        function x(v) { return Math.max(0, Math.min(100, (Number(v) - lo) / (hi - lo) * 100)); }
        var smin = r.threshold_min !== null && r.threshold_min !== undefined, smax = r.threshold_max !== null && r.threshold_max !== undefined;
        var h = '<div class="dtc-al-bar">';
        if (smin) h += '<i class="zone" style="left:0;width:' + x(r.threshold_min) + '%"></i>';
        if (smax) h += '<i class="zone" style="left:' + x(r.threshold_max) + '%;right:0"></i>';
        // 4 Dec: a threshold close to a limit (j4: 140 of 150) goes on a second line, under the limit, not over it
        function near(v) { var p = x(v); return p < 12 || p > 88; }
        var two = (smin && near(r.threshold_min)) || (smax && near(r.threshold_max));
        h += '</div><div class="dtc-al-scale' + (two ? ' two' : '') + '"><span class="e">' + num(lo) + '</span>' +
            (smin ? '<span class="s' + (near(r.threshold_min) ? ' low' : '') + '" style="left:' + x(r.threshold_min) + '%">' + num(r.threshold_min) + '</span>' : '') +
            (smax ? '<span class="s' + (near(r.threshold_max) ? ' low' : '') + '" style="left:' + x(r.threshold_max) + '%">' + num(r.threshold_max) + '</span>' : '') +
            '<span class="e d">' + num(hi) + '</span></div>';
        return h;
    }
    function thresholdField(r, b) {
        var v = r['threshold_' + b];
        if (v === null || v === undefined) return '<div class="dtc-al-field empty"><span>' + (b === 'min' ? 'Min' : 'Max') + ' threshold</span><em>no alarm</em></div>';
        return '<label class="dtc-al-field"><span>' + (b === 'min' ? 'Alarm at ≤' : 'Alarm at ≥') + '</span>' +
            '<input type="number" step="0.1" value="' + esc(v) + '" data-b="' + b + '" data-before="' + esc(v) + '">' +
            '<em>' + (r['source_' + b] ? 'set by operator' : 'from DT build') + '</em></label>';
    }
    function loadAlarms() {
        var listEl = root.querySelector('.dtc-al-list');
        getJ('/alarms').then(function (j) {
            root.querySelector('.dtc-a-title').textContent = 'Alarm thresholds · ' + j.device;
            listEl.innerHTML = j.alarms.length ? '' : '<div class="dtc-empty">No alarm in this DT.</div>';
            j.alarms.forEach(function (r) {
                var u = r.unit && r.unit !== 'dimensionless' ? r.unit : '';
                var d = document.createElement('div');
                d.className = 'dtc-al';
                d.innerHTML = '<div class="dtc-al-h"><b>' + esc(r.quantity) + '</b>' + (u ? '<span class="u">' + esc(u) + '</span>' : '') +
                    '<span class="lim">limits ' + num(r.min) + ' … ' + num(r.max) + '</span></div>' + thresholdBar(r) +
                    '<div class="dtc-al-in">' + thresholdField(r, 'min') + thresholdField(r, 'max') +
                    '<button type="button" class="dtc-btn dtc-al-save" disabled>Save</button></div>';
                var ins = d.querySelectorAll('input'), bs = d.querySelector('.dtc-al-save');
                function changedInputs() { return Array.prototype.filter.call(ins, function (i) { return i.value !== '' && Number(i.value) !== Number(i.dataset.before); }); }
                Array.prototype.forEach.call(ins, function (i) {
                    i.addEventListener('input', function () { var c = changedInputs().length; bs.disabled = !c; d.classList.toggle('changed', !!c); });
                    i.addEventListener('keydown', function (e) { if (e.key === 'Enter' && !bs.disabled) bs.click(); });
                });
                bs.onclick = function () {
                    var c = changedInputs(), done = [];
                    bs.disabled = true; bs.textContent = 'Saving…';
                    c.reduce(function (p, i) {
                        return p.then(function () {
                            return postJ('/alarms', { quantity: r.quantity, threshold: i.dataset.b, value: i.value }).then(function (o) {
                                done.push(o.threshold + ' ' + (o.before !== null && o.before !== undefined ? num(o.before) + ' → ' : '') + num(o.value));
                            });
                        });
                    }, Promise.resolve()).then(function () {
                        outcome('.dtc-a-outcome', '✓ ' + r.quantity + ': ' + done.join(', '), 'ok');
                    }).catch(function (e) { outcome('.dtc-a-outcome', r.quantity + ' not saved: ' + e.message, 'error'); })
                      .finally(loadAlarms);
                };
                listEl.appendChild(d);
            });
        }).catch(function (e) { listEl.innerHTML = '<div class="dtc-empty">' + esc(e.message) + '</div>'; });
    }
    var openTabName = 'chat';

    // ---------------------------------------------------------------- 1 Dec: Steps of the job of the bridge (2 Dec: new layout)
    function loadSteps() {
        getJ('/job').then(function (j) {
            var L = j.job, card = root.querySelector('.dtc-s-card'), empty = root.querySelector('.dtc-s-empty');
            var tit = root.querySelector('.dtc-s-title'), badge = root.querySelector('.dtc-s-state');
            if (!L) {
                tit.textContent = 'Steps · ' + j.device; badge.className = 'dtc-s-state'; badge.textContent = '';
                card.classList.add('hidden'); empty.classList.remove('hidden'); return;
            }
            card.classList.remove('hidden'); empty.classList.add('hidden');
            tit.textContent = L.type === 'station' ? 'Station ' + L.from + ' ⇄ ' + L.to : 'Sequence of ' + L.steps.length + ' steps';   // 3 Dec: keys of the job in English
            badge.className = 'dtc-s-state ' + L.state; badge.textContent = L.state;
            var n = L.steps.length, done = L.state === 'done' ? n : Math.max(0, (L.step || 1) - 1);
            var meta = [['Started', L.started], [L.ended ? 'Ended' : 'Updated', L.ended || L.updated || '–'], ['Speed', L.speed + '%']];
            if (L.type === 'station') meta.unshift(['Cycle', L.cycle + ' of ' + L.cycles]);
            root.querySelector('.dtc-s-meta').innerHTML = meta.map(function (m) { return '<div><span>' + m[0] + '</span><b>' + esc(m[1]) + '</b></div>'; }).join('');
            root.querySelector('.dtc-s-prog-bar i').style.width = (n ? done / n * 100 : 0) + '%';
            root.querySelector('.dtc-s-prog').className = 'dtc-s-prog ' + L.state;
            root.querySelector('.dtc-s-prog-t').textContent = (L.state === 'running' ? 'step ' + L.step : done) + ' of ' + n;
            var err = root.querySelector('.dtc-s-err');
            err.classList.toggle('hidden', !L.error); err.textContent = L.error || '';
            root.querySelector('.dtc-s-list').innerHTML = L.steps.map(function (p, i) {
                var k = i + 1, cls = 'waiting';
                if (k < L.step || (k === L.step && L.state === 'done')) cls = 'done';
                else if (k === L.step) cls = L.state === 'running' ? 'now' : 'error';
                return '<li class="' + cls + '"><span class="m">' + (cls === 'done' ? '✓' : cls === 'error' ? '!' : k) + '</span><span class="t">' + esc(p) + '</span></li>';
            }).join('');
            var nowStr = root.querySelector('.dtc-s-list li.now');
            if (nowStr && L.state === 'running') nowStr.scrollIntoView({ block: 'nearest' });
        }).catch(function (e) { root.querySelector('.dtc-s-title').textContent = 'Steps: ' + e.message; });
    }
    timers.push(setInterval(function () { if (openTabName === 'steps') loadSteps(); }, 1500));

    // ---------------------------------------------------------------- 1 Dec: points of the station, in the DT (2 Dec: new layout, Go)
    function pointClass(p) { return !p ? 'missing' : p.state === 'ok' ? 'ok' : (p.state.indexOf('warning') === 0 ? 'warning' : 'refused'); }
    function pose(r, q) {
        var p = r[q], c = pointClass(p);
        var h = '<div class="dtc-pt-pose ' + c + '"><div class="dtc-pt-ph"><i></i>' + (q === 'up' ? 'Up' : 'Down') + '</div>';
        if (!p) return h + '<div class="dtc-pt-j muted">not saved</div><div class="dtc-pt-b"><button type="button" class="ed" data-q="' + q + '">Add</button></div></div>';
        return h + '<div class="dtc-pt-j" title="' + esc(p.state + (p.when ? ' · saved ' + p.when : '')) + '">J1 ' + num(p.j1) + ' · J2 ' + num(p.j2) +
            ' · J3 ' + num(p.j3) + ' · J4 ' + num(p.j4) + '</div><div class="dtc-pt-z">' + (p.z === null || p.z === undefined ? 'typed by hand' : 'z ' + num(p.z) + ' mm') +
            '</div><div class="dtc-pt-b"><button type="button" class="go" data-q="' + q + '"' + (c === 'refused' ? ' disabled title="outside the limits of the DT"' :
            ' title="the arm goes there now' + (q === 'down' ? ', passing through ' + esc(r.name) + ' up' : '') + '"') + '>▶ Go</button>' +
            '<button type="button" class="ed" data-q="' + q + '">Edit</button></div></div>';
    }
    function which(v) {
        if (v) Array.prototype.forEach.call(root.querySelectorAll('.dtc-seg input'), function (i) { i.checked = i.value === v; });
        var s = root.querySelector('.dtc-seg input:checked'); return s ? s.value : 'up';
    }
    function fillForm(name, q, p) {   // "Edit" / "Add": the form below, filled in
        root.querySelector('.dtc-p-name').value = name; which(q);
        Array.prototype.forEach.call(root.querySelectorAll('.dtc-p-joints input'), function (i) { i.value = p ? p[i.dataset.j] : ''; });
        var f = root.querySelector('.dtc-p-form'); f.classList.add('highlight'); setTimeout(function () { f.classList.remove('highlight'); }, 1400);
        f.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
    var inMoto = false;
    function goToPoint(name, q, btn) {   // 2 Dec: Go moves the arm at once (decision of the author), with the checks of the DT and the bridge
        if (inMoto) return;
        inMoto = true;
        Array.prototype.forEach.call(root.querySelectorAll('.dtc-pt .go'), function (b) { b.disabled = true; });
        btn.textContent = 'Moving…';
        outcome('.dtc-p-outcome', 'Moving to ' + name + ' ' + q + (q === 'down' ? ' (through ' + name + ' up)' : '') + '…', 'job');
        postJ('/points/action', { action: 'go', name: name, which: q }).then(function (r) {
            outcome('.dtc-p-outcome', '▶ ' + name + ' ' + q + ': ' + r.message + (r.warning ? ' · ⚠ ' + r.warning : ''), r.warning ? 'warning' : 'ok');
        }).catch(function (e) { outcome('.dtc-p-outcome', 'Not moved: ' + e.message, 'error'); })
          .finally(function () { inMoto = false; loadPoints(); });
    }
    root.querySelector('.dtc-p-write').addEventListener('click', function () {
        var b = this, g = {};
        Array.prototype.forEach.call(root.querySelectorAll('.dtc-p-joints input'), function (i) { g[i.dataset.j] = i.value; });
        var name = root.querySelector('.dtc-p-name').value.trim(), q = which();
        b.disabled = true;
        postJ('/points/action', { action: 'write', name: name, which: q, joints: g }).then(function (r) {
            outcome('.dtc-p-outcome', '✓ ' + r.message + ' (' + r.pose.state + ')', r.pose.state === 'ok' ? 'ok' : 'warning'); loadPoints();
        }).catch(function (e) { outcome('.dtc-p-outcome', 'Not saved: ' + e.message, 'error'); })
          .finally(function () { b.disabled = false; });
    });
    function loadPoints() {
        var listEl = root.querySelector('.dtc-pt-list');
        getJ('/points').then(function (j) {
            root.querySelector('.dtc-p-title').textContent = 'Points · ' + j.device;
            var dl = root.querySelector('.dtc-p-names');
            if (dl) dl.innerHTML = j.points.map(function (r) { return '<option value="' + esc(r.name) + '">'; }).join('');
            listEl.innerHTML = j.points.length ? '' : '<div class="dtc-empty">No point yet.<br><span>Add one below: move the arm by hand and save its pose.</span></div>';
            j.points.forEach(function (r) {
                var d = document.createElement('div');
                d.className = 'dtc-pt';
                d.innerHTML = '<div class="dtc-pt-name">' + esc(r.name) + '</div>' + pose(r, 'up') + pose(r, 'down') +
                    '<button type="button" class="dtc-pt-del" title="Delete the point ' + esc(r.name) + '"><svg viewBox="0 0 24 24"><path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg></button>';
                Array.prototype.forEach.call(d.querySelectorAll('.go'), function (b) {
                    if (inMoto) b.disabled = true;
                    b.onclick = function () { goToPoint(r.name, b.dataset.q, b); };
                });
                Array.prototype.forEach.call(d.querySelectorAll('.ed'), function (b) { b.onclick = function () { fillForm(r.name, b.dataset.q, r[b.dataset.q]); }; });
                d.querySelector('.dtc-pt-del').onclick = function () {
                    if (!window.confirm('Delete the point ' + r.name + ' from the DT?')) return;
                    postJ('/points/action', { action: 'delete', name: r.name }).then(function () { outcome('.dtc-p-outcome', 'Point ' + r.name + ' deleted', 'ok'); loadPoints(); })
                        .catch(function (e) { outcome('.dtc-p-outcome', e.message, 'error'); });
                };
                listEl.appendChild(d);
            });
        }).catch(function (e) { listEl.innerHTML = '<div class="dtc-empty">' + esc(e.message) + '</div>'; });
    }
    root.querySelector('.dtc-p-save').addEventListener('click', function () {
        var b = this;
        var name = root.querySelector('.dtc-p-name').value.trim(), q = which();
        b.disabled = true;
        postJ('/points/action', { action: 'save', name: name, which: q }).then(function (r) {
            outcome('.dtc-p-outcome', '✓ ' + r.message + ': J1 ' + num(r.pose.j1) + ', J2 ' + num(r.pose.j2) + ', J3 ' + num(r.pose.j3) + ', J4 ' + num(r.pose.j4) +
                ', z ' + num(r.pose.z) + ' mm (' + r.pose.state + ')', r.pose.state === 'ok' ? 'ok' : 'warning');
            if (q === 'up') which('down');
            loadPoints();
        }).catch(function (e) { outcome('.dtc-p-outcome', 'Not saved: ' + e.message, 'error'); })
          .finally(function () { b.disabled = false; });
    });
    Array.prototype.forEach.call(root.querySelectorAll('.dtc-tab'), function (t) { t.onclick = function () { openTab(t.dataset.tab); }; });

    // ---------------------------------------------------------------- documents
    var collections = [];
    function loadCollections(choose) {
        return getJ('/collections').then(function (r) {
            collections = r.collections;
            [$('.dtc-d-collection')].forEach(function (sel) {
                var before = choose || sel.value;
                sel.innerHTML = '';
                collections.forEach(function (c) {
                    var o = document.createElement('option');
                    o.value = c.name; o.textContent = c.name + ' (' + c.file.length + ' file)';
                    sel.appendChild(o);
                });
                if (before) sel.value = before;
                if (!sel.value && sel.options.length) sel.selectedIndex = 0;
            });
            showCollection();
        }).catch(function (e) { $('.dtc-d-msg').textContent = 'Collections not available: ' + e.message; });
    }
    function showCollection() {
        var c = collections.filter(function (x) { return x.name === $('.dtc-d-collection').value; })[0];
        if (!c) return;
        $('.dtc-d-title').textContent = c.name + (c.fixed ? ' · read only' : '');
        var ind = c.indice || '';
        $('.dtc-d-index').textContent = c.fixed ? 'The documents used in the tests of the thesis (folder manuals/).' :
            (ind === 'running' ? 'Preparing the search in the documents (embeddings with Ollama)…' :
             ind.indexOf('error') === 0 ? 'Search not prepared yet (' + ind + '): the build will prepare it by itself.' :
             'Folder documents/' + c.name + '/.');
        $('.dtc-d-file').innerHTML = c.file.length ? c.file.map(function (f) {
            var link = f.pdf ? '<a target="_blank" href="' + url + '/collections/pdf?collection=' + encodeURIComponent(c.name) + '&file=' + encodeURIComponent(f.file) + '">open</a>' : '';
            return '<tr><td>' + esc(f.title) + '<div class="dtc-card-s">' + esc(f.file) + '</div></td><td>' + f.pages +
                (f.empty ? ' <span class="dtc-chip-s" title="pages without text: maybe images">' + f.empty + ' without text</span>' : '') +
                '</td><td>' + link + '</td></tr>';
        }).join('') : '<tr><td colspan="3" class="dtc-card-s">No document: upload one below.</td></tr>';
        $('.dtc-d-upload').classList.toggle('hidden', c.fixed);
        if (ind === 'running') setTimeout(function () { loadCollections(); }, 4000);
    }
    $('.dtc-d-collection').onchange = showCollection;
    $('.dtc-d-create').onclick = function () {
        var n = $('.dtc-d-new').value.trim();
        if (!n) { $('.dtc-d-msg').textContent = 'Write the name of the new collection.'; return; }
        postJ('/collections', { name: n }).then(function (r) { $('.dtc-d-new').value = ''; $('.dtc-d-msg').textContent = 'Collection "' + r.name + '" created: upload the PDFs.'; return loadCollections(r.name); })
            .catch(function (e) { $('.dtc-d-msg').textContent = e.message; });
    };
    $('.dtc-d-send').onclick = function () {
        var files = Array.prototype.slice.call($('.dtc-d-pdf').files || []);
        var coll = $('.dtc-d-collection').value, tit = $('.dtc-d-tit').value.trim();
        if (!files.length) { $('.dtc-d-msg').textContent = 'Choose one or more PDFs.'; return; }
        var btn = $('.dtc-d-send'); btn.disabled = true;
        var done = [];
        (function next(i) {
            if (i >= files.length) {
                btn.disabled = false; $('.dtc-d-pdf').value = ''; $('.dtc-d-tit').value = '';
                $('.dtc-d-msg').textContent = done.join(' · ');
                loadCollections(coll); return;
            }
            var f = files[i];
            $('.dtc-d-msg').textContent = 'Uploading ' + f.name + ' (' + (i + 1) + ' of ' + files.length + ')…';
            fetch(url + '/collections/upload?collection=' + encodeURIComponent(coll) + '&name=' + encodeURIComponent(f.name) +
                  '&title=' + encodeURIComponent(files.length === 1 ? tit : ''), { method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: f })
                .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error); return j; }); })
                .then(function (j) { done.push(f.name + ': ' + j.pages + ' pages' + (j.empty ? ', ' + j.empty + ' without text' : '')); })
                .catch(function (e) { done.push(f.name + ': ' + e.message); })
                .finally(function () { next(i + 1); });
        })(0);
    };

    // ---------------------------------------------------------------- attachments of the conversation
    var convCollection = '', pending = [], convAttachments = [];
    var clip = $('.dtc-clip'), fileIn = $('.dtc-file'), chips = $('.dtc-attachments');
    function showPending() {
        chips.innerHTML = pending.map(function (f, i) { return '<span class="dtc-chip-f">📄 ' + esc(f.name) + ' <button type="button" data-i="' + i + '" title="remove">×</button></span>'; }).join('');
        chips.classList.toggle('hidden', !pending.length);
        Array.prototype.forEach.call(chips.querySelectorAll('button'), function (b) { b.onclick = function () { pending.splice(+b.dataset.i, 1); showPending(); }; });
    }
    clip.onclick = function () { fileIn.click(); };
    fileIn.onchange = function () {
        Array.prototype.forEach.call(fileIn.files || [], function (f) { if (/\.pdf$/i.test(f.name)) pending.push(f); });
        fileIn.value = ''; showPending(); input.focus();
    };
    // drag and drop of PDFs onto the chat: they join the files chosen with the clip
    var zona = $('[data-panel="chat"]'), depth = 0;
    function withFile(ev) { return ev.dataTransfer && Array.prototype.indexOf.call(ev.dataTransfer.types || [], 'Files') >= 0; }
    zona.addEventListener('dragenter', function (ev) { if (!withFile(ev)) return; ev.preventDefault(); depth++; zona.classList.add('dtc-drop'); });
    zona.addEventListener('dragover', function (ev) { if (!withFile(ev)) return; ev.preventDefault(); ev.dataTransfer.dropEffect = 'copy'; });
    zona.addEventListener('dragleave', function (ev) { if (!withFile(ev)) return; depth = Math.max(0, depth - 1); if (!depth) zona.classList.remove('dtc-drop'); });
    zona.addEventListener('drop', function (ev) {
        if (!withFile(ev)) return;
        ev.preventDefault(); depth = 0; zona.classList.remove('dtc-drop');
        var discarded = [];
        Array.prototype.forEach.call(ev.dataTransfer.files || [], function (f) {
            if (/\.pdf$/i.test(f.name) || f.type === 'application/pdf') pending.push(f); else discarded.push(f.name);
        });
        showPending();
        if (discarded.length) row('llm error', 'I accept only PDFs: I did not add ' + discarded.map(esc).join(', ') + '.');
        input.focus();
    });

    function uploadAttachments(note) {     // uploads the files chosen with the clip into the collection of this conversation
        var listEl = pending.slice(); pending = []; showPending();
        var name = convCollection || ('chat ' + new Date().toLocaleString('en-GB', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }).replace(/[\/:,]/g, '-').replace(/\s+/g, ' '));
        var crea = convCollection ? Promise.resolve({ name: convCollection }) : postJ('/collections', { name: name });
        return crea.then(function (r) {
            convCollection = r.name;
            var done = [];
            return listEl.reduce(function (p, f, i) {
                return p.then(function () {
                    note.innerHTML = '<div class="dtc-waiting"><span class="dtc-dots"><i></i><i></i><i></i></span>Uploading ' + esc(f.name) + ' (' + (i + 1) + ' of ' + listEl.length + ') and reading its pages…</div>';
                    return fetch(url + '/collections/upload?collection=' + encodeURIComponent(convCollection) + '&name=' + encodeURIComponent(f.name),
                                 { method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: f })
                        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error); return j; }); })
                        .then(function (j) { convAttachments.push(j.file); done.push(esc(f.name) + ': ' + j.pages + ' pages' + (j.empty ? ', ' + j.empty + ' without text' : '') +
                            (j.warning ? ' <span class="ko">(' + esc(j.warning) + ')</span>' : '')); })
                        .catch(function (e) { done.push(esc(f.name) + ': <span class="ko">' + esc(e.message) + '</span>'); });
                });
            }, Promise.resolve()).then(function () { return done; });
        });
    }

    // ---------------------------------------------------------------- actions proposed by the chat (actions.py)
    // The model only proposes: nothing happens until the operator clicks Confirm here.
    function actionCard(dove, az) {
        var c = document.createElement('div');
        c.className = 'dtc-action' + (az.kind === 'arm' ? ' arm' : '') + (az.warning ? ' warning' : '');
        c.innerHTML = '<div class="dtc-action-t">' + (az.kind === 'arm' ? '🦾 Command to the arm' : '🔔 Action on an alarm') +
            ' · to confirm</div><div class="dtc-action-d">' + esc(az.description) + '</div>' +
            (az.steps && az.steps.length ? '<ol class="dtc-action-steps">' + az.steps.map(function (p) { return '<li>' + esc(p) + '</li>'; }).join('') + '</ol>' : '') +
            (az.warning ? '<div class="dtc-action-w">⚠ Warning: ' + esc(az.warning) + '</div>' : '') +
            '<div class="dtc-actions"><button type="button" class="dtc-btn dtc-az-si">Confirm</button>' +
            '<button type="button" class="dtc-btn sec dtc-az-no">Cancel</button></div><div class="dtc-action-e"></div>';
        dove.appendChild(c);
        function decide(yes) {
            c.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
            c.querySelector('.dtc-action-e').textContent = yes ? 'Executing…' : 'Cancelling…';
            postJ('/action', { id: az.id, confirm: yes }).then(function (r) {
                c.classList.add(r.ok ? (yes ? 'done' : 'cancelled') : 'failed');
                c.querySelector('.dtc-action-t').textContent = (az.kind === 'arm' ? '🦾 Command to the arm' : '🔔 Action on an alarm') +
                    (yes ? (r.ok ? ' · executed' : ' · not executed') : ' · cancelled');
                c.querySelector('.dtc-action-e').textContent = (r.message || '') + ' · ' +
                    new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
                c.querySelector('.dtc-actions').remove();
            }).catch(function (e) { c.querySelector('.dtc-action-e').textContent = 'Error: ' + e.message;
                                     c.querySelectorAll('button').forEach(function (b) { b.disabled = false; }); });
        }
        c.querySelector('.dtc-az-si').onclick = function () { decide(true); };
        c.querySelector('.dtc-az-no').onclick = function () { decide(false); };
    }

    // ---------------------------------------------------------------- building a DT, inside the conversation
    var card = null, seen = 0, jobId = null, polling = false, buildState = null, qa = [], sentMsg = '';
    var TOOL_NAMES = { list_documents: 'Lists the documents', list_quantities: 'Reads the quantities again',
                 list_alarm_rules: 'Reads the alarm rules again', dt_summary: 'Reads the whole DT again' };
    function describe(e) {
        var a = e.args || {}, t = e.tool;
        if (t === 'search_manual') return 'Searches the documents: «' + esc(a.query || '') + '»';
        if (t === 'read_page') return 'Reads page ' + esc(a.page) + (a.document ? ' of ' + esc(a.document) : '');
        if (t === 'describe_quantity') {
            var lim = (a.min_value != null || a.max_value != null) ? 'limits ' + (a.min_value != null ? a.min_value : '?') + ' … ' + (a.max_value != null ? a.max_value : '?') : '';
            var v = [a.unit ? 'unit ' + a.unit : '', lim].filter(Boolean).join(', ');
            return '<span class="typing">Writes ' + esc(a.key) + '</span>' + (v ? ': ' + esc(v) : '') +
                   (a.source ? ' <span class="dtc-card-s">(' + esc(String(a.source).slice(0, 90)) + ')</span>' : '');
        }
        if (t === 'add_limit_alarm') return '<span class="typing">Alarm</span> on ' + esc(a.key) + ' near the ' + (a.bound === 'min' ? 'minimum' : 'maximum') + ', margin ' + esc(a.margin);
        if (t === 'add_margin_field') return '<span class="typing">Calculated field</span>: distance of ' + esc(a.key) + ' from the ' + (a.bound === 'min' ? 'minimum' : 'maximum');
        if (t === 'create_device') return '<span class="typing">Creates the device</span> with the quantities ' + esc((a.keys || []).join(', '));
        return esc(TOOL_NAMES[t] || t);
    }
    function eventRow(e) {
        var txt;
        if (e.kind === 'tool') {
            if (e.tool === 'ask_operator') return null;
            txt = (e.ok ? '' : '<span class="ko">Refused: </span>') + describe(e) +
                  (e.ok ? '' : '<div class="ko">' + esc(String(e.result || '').replace(/^ERRORE?:\s*/, '').slice(0, 220)) + '</div>');
        } else if (e.kind === 'question') txt = '<span class="dom">Question ' + qa.length + '</span> on ' + esc((e.keys || []).join(', ')) + ' (below, in "Questions of the LLM")';
        else if (e.kind === 'answer') txt = '<span class="dom">Answer ' + qa.length + ':</span> ' + esc(e.text) +
            (e.recorded != null && e.recorded !== e.text ? ' (recorded: ' + esc(e.recorded) + ')' : '');
        else if (e.kind === 'clarification') txt = '<span class="dom">Answer not clear:</span> «' + esc(e.answer) + '». ' + esc(e.text);
        else if (e.kind === 'check') txt = '<span class="dom">End-of-work check:</span> ' + esc((e.details || []).join('; '));
        else if (e.kind === 'error') txt = '<span class="ko">' + esc(e.text) + '</span>';
        else txt = '<span class="ok">' + esc(e.text) + '</span>';
        var li = document.createElement('li');
        li.innerHTML = '<span class="now">' + esc(e.time) + '</span><span>' + txt + '</span>';
        return li;
    }
    function differences(d) {
        function v(z) { return z == null || z === '' ? '<span class="dtc-card-s">empty</span>' : esc(typeof z === 'object' ? JSON.stringify(z) : z); }
        if (!d.length) return '<div class="dtc-card-t">What changed</div><div class="dtc-card-s">Nothing: the DT stayed as it was.</div>';
        return '<div class="dtc-card-t">What changed</div><table class="dtc-sheet dtc-diff"><thead><tr><th>What</th><th>Before</th><th>After</th></tr></thead><tbody>' +
            d.map(function (x) { return '<tr><td><b>' + esc(x.what) + '</b></td><td class="before">' + v(x.before) + '</td><td class="after">' + v(x.after) + '</td></tr>'; }).join('') +
            '</tbody></table><div class="dtc-card-t">The DT now</div>';
    }
    function sheetEl(dt) {
        var q = dt.quantities || {};
        function v(z) { return z == null || z === '' ? '<span class="dtc-card-s">–</span>' : esc(z); }
        var rows = (dt.declared_keys || Object.keys(q)).map(function (k) {
            var x = q[k] || {}, p = x.provenance || {};
            var who = Object.keys(p).map(function (f) { return '<span class="dtc-chip-s ' + (p[f] === 'operator' || p[f] === 'operator' ? 'op' : 'doc') + '">' + esc(f) + ': ' + esc(p[f]) + '</span>'; }).join(' ');
            return '<tr><td><b>' + esc(k) + '</b><div class="dtc-card-s">' + esc(String(x.meaning || 'not documented').slice(0, 110)) + '</div></td><td>' + v(x.unit) +
                   '</td><td>' + v(x.min) + '</td><td>' + v(x.max) + '</td><td>' + who +
                   (x.source ? '<div class="dtc-card-s">' + esc(String(x.source).slice(0, 120)) + '</div>' : '') + '</td></tr>';
        }).join('');
        return '<table class="dtc-sheet"><thead><tr><th>Quantity</th><th>Unit</th><th>Min</th><th>Max</th><th>Who said it and source</th></tr></thead><tbody>' +
               rows + '</tbody></table><div class="dtc-card-s">' + (dt.alarm_rules || []).length + ' alarm rules, ' +
               (dt.calculated_fields || []).length + ' calculated fields.</div>';
    }
    function shortTime(o) { return String(o || '').slice(0, 5); }
    function showQA(waiting) {
        var box = card.querySelector('.dtc-kc-qa');
        box.classList.toggle('hidden', !qa.length);
        box.querySelector('.dtc-kc-qa-l').innerHTML = qa.map(function (d, i) {
            var isOpen = waiting && i === qa.length - 1 && d.answer == null, r = '';
            (d.attempts || []).forEach(function (pv) {
                r += '<div class="dtc-qa-r"><span>' + esc(pv.answer) + '</span><span class="dtc-qa-time">' + esc(shortTime(pv.time)) + '</span></div>' +
                     '<div class="dtc-qa-clar">' + esc(pv.text) + '</div>';
            });
            if (d.answer != null) r += '<div class="dtc-qa-r"><span>' + esc(d.answer) + '</span><span class="dtc-qa-time">' + esc(shortTime(d.answerTime)) + '</span></div>' +
                (d.recorded != null ? '<div class="dtc-qa-rec">recorded: <b>' + esc(d.recorded) + '</b></div>' : '');
            else if (isOpen && sentMsg) r += '<div class="dtc-qa-r sent"><span>' + esc(sentMsg) + '</span><span class="dtc-qa-time">sending…</span></div>';
            else if (isOpen) r += '<div class="dtc-qa-h">Write the answer in the box below, or <button type="button" class="dtc-btn sec dtc-qa-dontknow">I don\'t know</button></div>';
            return '<div class="dtc-qa ' + (isOpen && !sentMsg ? 'open' : 'closed') + '"><div class="dtc-qa-t"><span class="dtc-qa-n">Question ' + (i + 1) + '</span><span>on ' +
                   esc(d.keys.join(', ')) + '</span><span class="dtc-qa-time">' + esc(shortTime(d.time)) + '</span></div><div class="dtc-qa-d">' + esc(d.text) + '</div>' + r + '</div>';
        }).join('');
        var b = box.querySelector('.dtc-qa-dontknow');
        if (b) b.onclick = function () { answerBuild("I don't know"); };
    }
    function composer(isWaiting) {
        var last = qa[qa.length - 1];
        input.placeholder = isWaiting && last ? 'Answer question ' + qa.length + ' (' + last.keys.join(', ') + ')… (Enter to send)' : 'Write a question or what you want to create…';
        $('.dtc-dontknow').classList.toggle('hidden', !isWaiting);
    }
    function startCard(j) {
        if (card && jobId === j.id) return;
        card = row('llm', '<div class="dtc-kc"><div class="dtc-kc-t"></div><div class="dtc-card-s dtc-kc-i"></div>' +
            '<details class="dtc-kc-steps" open><summary class="dtc-card-s">Steps of the LLM</summary><ol class="dtc-k-events"></ol></details>' +
            '<div class="dtc-kc-qa hidden"><div class="dtc-card-s">Questions of the LLM</div><div class="dtc-kc-qa-l"></div></div>' +
            '<div class="dtc-kc-outcome"></div><div class="dtc-actions"><button type="button" class="dtc-btn sec dtc-kc-stop">Stop</button></div></div>');
        card.classList.add('dtc-k');
        jobId = j.id; seen = 0; qa = []; sentMsg = '';
        card.querySelector('.dtc-kc-stop').onclick = function () { postJ('/build_status/stop').then(function () { refresh(); }); };
        refresh(true);
    }
    function refresh(all) {
        getJ('/build_status?since=' + (all ? 0 : seen)).then(function (j) {
            if (!j.state || !card) return;
            if (all) { card.querySelector('.dtc-k-events').innerHTML = ''; qa = []; }
            (j.events || []).forEach(function (e) {
                if (e.kind === 'question') qa.push({ keys: e.keys || [], text: e.text, time: e.time, attempts: [] });
                else if (e.kind === 'clarification' && qa.length) { qa[qa.length - 1].attempts.push({ answer: e.answer, text: e.text, time: e.time }); sentMsg = ''; }
                else if (e.kind === 'answer' && qa.length) { var u = qa[qa.length - 1]; u.answer = e.text; u.recorded = e.recorded; u.answerTime = e.time; sentMsg = ''; }
                var li = eventRow(e); if (li) card.querySelector('.dtc-k-events').appendChild(li);
            });
            seen = j.n_events;
            buildState = j.state;
            var isRunning = j.state === 'running' || j.state === 'waiting';
            building = isRunning;
            var min = Math.floor(j.seconds / 60), sec = Math.round(j.seconds % 60);
            var isUpdate = j.parameters && j.parameters.mode === 'update';
            card.querySelector('.dtc-kc-t').textContent = (isRunning ? (isUpdate ? 'Updating the DT "' : 'Building the DT "') : 'DT "') + j.device + '"' +
                (isRunning ? '' : ({ ended: isUpdate ? ': updated' : ': done', stopped: ': stopped', error: ': failed' })[j.state] || '');
            card.querySelector('.dtc-kc-i').textContent = (j.parameters.model || '') + ' · documents: ' + j.parameters.collection + ' · quantities: ' + j.parameters.quantities.join(', ') +
                ' · ' + min + ' min ' + sec + ' s';
            var waiting = j.state === 'waiting' && !!j.question;
            showQA(waiting);
            if (waiting) { if (setStatus) setStatus('busy', 'waiting for your answer'); composer(true); }
            else composer(false);
            card.querySelector('.dtc-kc-stop').classList.toggle('hidden', !isRunning);
            if (!isRunning) {
                card.querySelector('.dtc-kc-steps').open = false;
                var es = card.querySelector('.dtc-kc-outcome');
                es.innerHTML = j.state === 'error' ? '<div class="dtc-err">' + esc(j.error) + '</div>' :
                    (isUpdate ? differences(j.differences || []) : '') + (j.result ? sheetEl(j.result) : '') + (j.answer ? '<div class="dtc-msg llm">' + md(j.answer) + '</div>' : '') +
                    (isUpdate ? '' : '<div class="dtc-card-s">To send it the data of the arm, in a terminal in the folder of the repository: <code class="cmd">python bridge/dobot_bridge.py --device "' + esc(j.device) + '"</code></div>');
                if (j.state === 'ended' && !card.dataset.used) {
                    card.dataset.used = '1';
                    useDevice(j.device).then(function () { es.insertAdjacentHTML('beforeend', '<div class="ok">From now on the chat and the arm state read this DT.</div>'); scrollDown(); });
                }
                checkServer(); scrollDown();
                return;
            }
            scrollDown();
            if (!polling) { polling = true; setTimeout(function () { polling = false; refresh(false); }, 2000); }
        }).catch(function () {});
    }
    function answerBuild(t) {
        sentMsg = t; if (card) showQA(true); scrollDown();
        input.value = ''; autosize();
        postJ('/build_status/answer', { text: t }).then(function () { buildState = 'running'; composer(false); refresh(false); })
            .catch(function (e) { row('llm error', esc(e.message)); });
    }
    // Stop button: straight to the bridge, without the model (a stop must not wait 30 s for an answer)
    root.querySelector('.dtc-stop').addEventListener('click', function () {
        var b = this; b.disabled = true;
        postJ('/stop').then(function (r) {
            row('llm' + (r.ok ? '' : ' error'), '■ ' + (r.ok ? 'Arm stopped' : 'Stop failed') + ': ' + esc(r.message));
        }).catch(function (e) { row('llm error', 'Stop failed: ' + esc(e.message)); })
          .finally(function () { b.disabled = false; scrollDown(); });
    });
    // 1 Dec: Bridge button. The bridge runs on the Mac (bridge/bridge_service.py): the chat asks it to start
    // dobot_bridge.py --commands on the active DT, or to stop it (the arm is stopped first).
    var bBridge = root.querySelector('.dtc-bridge'), bridgeStatus = null, exitSeen = null;
    function showBridge(j) {
        bridgeStatus = j;
        var on = !!j.on, service = !(j.ok === false && j.message);
        bBridge.classList.toggle('on', on);
        bBridge.classList.toggle('error', !service || (!on && j.exit_code !== null && j.exit_code !== undefined && j.exit_code !== 0));
        bBridge.classList.toggle('stale', on && !!j.needs_restart);
        bBridge.querySelector('.dtc-bridge-t').textContent = !service ? 'Bridge: service off' :
            on ? (j.needs_restart ? 'Bridge on · new code: restart (Stop, then Start)' : 'Bridge on · Stop bridge') : 'Bridge off · Start bridge';
        bBridge.title = !service ? j.message :
            (on ? 'Reading the real arm for "' + j.device + '" since ' + (j.started || '') + '.' : 'Starts the bridge with the commands of the chat on the active DT "' + (j.device_chat || '') + '".') +
            ((j.lines && j.lines.length) ? '\n\nLast lines of the bridge:\n' + j.lines.join('\n') : '');
        if (!on && j.pid && j.exit_code !== null && j.exit_code !== undefined && exitSeen !== j.pid) {
            exitSeen = j.pid;         // the bridge ended by itself (port busy, arm off...): say why, once
            if (j.exit_code !== 0 && j.lines && j.lines.length)
                row('llm error', '■ The bridge stopped: ' + esc(j.lines.slice(-3).join(' · ')));
        }
    }
    function readBridge() {
        return fetch(url + '/bridge').then(function (r) { return r.json(); }).then(showBridge)
            .catch(function (e) { showBridge({ ok: false, message: 'chat server not reachable: ' + e.message }); });
    }
    bBridge.addEventListener('click', function () {
        var on = bridgeStatus && bridgeStatus.on, b = this; b.disabled = true;
        if (on) exitSeen = bridgeStatus.pid;   // stopped by the operator: no message of "stopped by itself"
        fetch(url + '/bridge/action', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                         body: JSON.stringify({ action: on ? 'stop' : 'start' }) })
            .then(function (r) { return r.json(); })
            .then(function (j) { row('llm' + (j.ok ? '' : ' error'), '■ ' + esc(j.message || '')); })
            .catch(function (e) { row('llm error', 'Bridge: ' + esc(e.message)); })
            .finally(function () { b.disabled = false; scrollDown(); setTimeout(readBridge, 1500); });
    });
    $('.dtc-dontknow').onclick = function () { answerBuild("I don't know"); };
    selDevice.addEventListener('change', function () { useDevice(selDevice.value); });

    root.querySelector('.dtc-new').addEventListener('click', function () {
        if (busy) return;
        if (building) return;
        history = []; convCollection = ''; convAttachments = []; pending = []; showPending(); card = null;
        Array.prototype.slice.call(msgs.querySelectorAll('.dtc-row')).forEach(function (el) { el.parentNode.removeChild(el); });
        box.classList.remove('dtc-started');
        input.value = ''; autosize();
        msgs.scrollTop = 0;
        input.focus();
    });
    examples.forEach(function (e) {
        var b = document.createElement('button');
        b.type = 'button'; b.className = 'dtc-example';
        b.innerHTML = '<span>' + e[0] + '</span>' + esc(e[1]);
        b.onclick = function () { ask(e[1]); };
        root.querySelector('.dtc-examples').appendChild(b);
    });
    modelSelect.addEventListener('change', function () { writePref('model', modelSelect.value); });
    fastChk.checked = readPref('fast') !== '0';   // on unless switched off in this browser (fast-mode test, 17 Nov)
    fastChk.addEventListener('change', function () { writePref('fast', fastChk.checked ? '1' : '0'); });
    // 1 Dec: the Fast switch is in the menu behind the three dots; a click elsewhere closes the menu
    var kebab = root.querySelector('.dtc-kebab'), menuPop = root.querySelector('.dtc-menu-pop');
    function closeMenu() { menuPop.classList.add('hidden'); kebab.classList.remove('open'); kebab.setAttribute('aria-expanded', 'false'); }
    kebab.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var openBtn = menuPop.classList.contains('hidden');
        menuPop.classList.toggle('hidden', !openBtn); kebab.classList.toggle('open', openBtn);
        kebab.setAttribute('aria-expanded', openBtn ? 'true' : 'false');
    });
    menuPop.addEventListener('click', function (ev) { ev.stopPropagation(); });
    document.addEventListener('click', closeMenu);
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') closeMenu(); });
    root.querySelector('.dtc-form').addEventListener('submit', function (ev) { ev.preventDefault(); ask(input.value); });
    input.addEventListener('input', autosize);
    input.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); ask(input.value); }
    });
    checkServer();
    loadModels();
    loadDevices();
    getJ('/build_status').then(function (j) { if (j.state === 'running' || j.state === 'waiting') startCard(j); }).catch(function () {});
    timers.push(setInterval(checkServer, 10000));
    readBridge();
    timers.push(setInterval(readBridge, 3000));
    self.dtcTimers = timers;
};

self.onResize = function () {};   // the layout is flexible: nothing to recompute

self.onDestroy = function () {
    (self.dtcTimers || []).forEach(function (t) { clearInterval(t); });
};
