// "Dobot arm state": the joints of the DT in real time, with their documented limits, the alarm
// thresholds and the distance from the limits, plus the latest alarms. It reads ThingsBoard through
// its REST API (the user's session) every second; it writes nothing.
self.onInit = function () {
    var root = self.ctx.$container[0];
    root.style.height = '100%';
    root.style.overflow = 'hidden';
    var settings = self.ctx.settings || {};
    var deviceName = settings.device || 'Dobot Magician (real arm)';
    var WINDOW_MS = (settings.windowSeconds || 120) * 1000;
    var JOINTS = [['j1', 'J1 · base'], ['j2', 'J2 · rear arm'], ['j3', 'J3 · forearm'], ['j4', 'J4 · servo']];
    var POSE = ['x', 'y', 'z', 'r'];
    var STATION = ['gripper', 'pump', 'station_running', 'sequence_running', 'sequence_step', 'cycle_count', 'cycle_time_s', 'gripper_grips'];
    var status = root.querySelector('.dts-state'), statusTxt = root.querySelector('.dts-state-txt');
    var jointsBox = root.querySelector('.dts-joints');
    var poseBox = root.querySelector('.dts-pose');
    var alarmsBox = root.querySelector('.dts-alarms');
    var devId = null, lim = {}, unit = {}, serie = {}, lastTs = 0, timers = [];

    function api(url) {   // GET on the ThingsBoard REST API with the session of the page
        if (self.ctx.http && self.ctx.http.get) {
            return new Promise(function (ok, ko) { self.ctx.http.get(url).subscribe(ok, ko); });
        }
        var t = localStorage.getItem('jwt_token');
        return fetch(url, { headers: t ? { 'X-Authorization': 'Bearer ' + t } : {} })
            .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); });
    }
    function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
    function num(v, d) { return (Math.round(v * Math.pow(10, d)) / Math.pow(10, d)).toLocaleString('en-GB'); }
    function nowStr(ms) { return new Date(ms).toLocaleTimeString('en-GB'); }
    function dayStr(ms) { return new Date(ms).toLocaleString('en-GB', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }); }

    JOINTS.forEach(function (j) {
        var d = document.createElement('div');
        d.className = 'dts-g'; d.id = 'dts-' + j[0];
        d.innerHTML = '<div class="dts-g-top"><span class="dts-g-name">' + j[1] + '</span><span class="dts-g-val">–</span></div>' +
                      '<div class="dts-g-info"></div><div class="dts-plot"><svg viewBox="0 0 300 70" preserveAspectRatio="none"></svg>' +
                      '<div class="dts-scale"></div></div>';
        jointsBox.appendChild(d);
        serie[j[0]] = [];
    });

    function findDevice() {   // without ctx.http: a twin that does not exist yet is not an error shown in red
        var t = localStorage.getItem('jwt_token');
        return fetch('/api/tenant/devices?deviceName=' + encodeURIComponent(deviceName),
                     { headers: t ? { 'X-Authorization': 'Bearer ' + t } : {} })
            .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); });
    }
    function readDT() {   // device id and, from the attributes written in phase 1, limits and thresholds
        return findDevice().then(function (dev) {
            devId = dev.id.id;
            return api('/api/plugins/telemetry/DEVICE/' + devId + '/values/attributes/SERVER_SCOPE');
        }).then(function (attrs) {
            var a = {};
            attrs.forEach(function (x) { a[x.key] = x.value; });
            JOINTS.concat(POSE.map(function (k) { return [k]; })).forEach(function (j) {
                var k = j[0], doc = {};
                try { doc = JSON.parse(a['dt_' + k] || '{}'); } catch (e) { doc = {}; }
                unit[k] = doc.unit || '';
                lim[k] = { min: a[k + '_min'], max: a[k + '_max'], amin: a[k + '_alarm_min'], amax: a[k + '_alarm_max'] };
            });
            var ks = JOINTS.map(function (j) { return j[0]; }).join(',');
            var now = Date.now();
            return api('/api/plugins/telemetry/DEVICE/' + devId + '/values/timeseries?keys=' + ks +
                       '&startTs=' + (now - WINDOW_MS) + '&endTs=' + now + '&limit=2000&orderBy=ASC');
        }).then(function (hist) {
            JOINTS.forEach(function (j) {
                serie[j[0]] = (hist[j[0]] || []).map(function (p) { return [p.ts, parseFloat(p.value)]; })
                    .filter(function (p) { return isFinite(p[1]); });   // 30 Nov: a key with no number showed NaN°
            });
        });
    }

    function draw(k) {
        var box = root.querySelector('#dts-' + k), pts = serie[k], L = lim[k] || {};
        var svg = box.querySelector('svg'), info = box.querySelector('.dts-g-info');
        var u = unit[k] || '°';
        if (!pts.length) { box.querySelector('.dts-g-val').textContent = '–'; info.textContent = 'no data'; svg.innerHTML = ''; return; }
        var v = pts[pts.length - 1][1];
        box.querySelector('.dts-g-val').textContent = num(v, 2) + u;
        var hasLim = L.min != null && L.max != null;
        var cls = '';
        if (hasLim) {
            var dMin = v - L.min, dMax = L.max - v;
            // 1 Dec: also the alarm thresholds (a changed threshold did not show, only the limits)
            info.textContent = 'limits ' + num(L.min, 0) + u + ' … ' + num(L.max, 0) + u +
                (L.amin != null || L.amax != null ? ' · alarms ' + (L.amin != null ? '≤ ' + num(L.amin, 1) + u : '') +
                 (L.amin != null && L.amax != null ? ' / ' : '') + (L.amax != null ? '≥ ' + num(L.amax, 1) + u : '') : '') + ' · ' +
                (dMax <= dMin ? num(dMax, 1) + u + ' from max' : num(dMin, 1) + u + ' from min');
            if (v < L.min || v > L.max) cls = 'outside';
            else if ((L.amax != null && v >= L.amax) || (L.amin != null && v <= L.amin)) cls = 'alert';
        } else {
            info.textContent = 'limits not documented in the DT';
        }
        box.className = 'dts-g' + (cls ? ' ' + cls : '');
        if (cls === 'alert') info.textContent += ' · beyond the alarm threshold';
        if (cls === 'outside') info.textContent += ' · OUT OF THE LIMITS';
        // y range: the limits if documented, otherwise the data (with some room)
        var vals = pts.map(function (p) { return p[1]; });
        var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
        if (hasLim) { lo = Math.min(lo, L.min); hi = Math.max(hi, L.max); }
        if (hi - lo < 1) { hi += 1; lo -= 1; }
        var pad = (hi - lo) * 0.06; lo -= pad; hi += pad;
        var now = Date.now(), t0 = now - WINDOW_MS;
        function X(t) { return Math.max(0, (t - t0) / WINDOW_MS * 300); }
        function Y(y) { return 70 - (y - lo) / (hi - lo) * 70; }
        var h = '';
        [['min', '#9aa7b5'], ['max', '#9aa7b5'], ['amin', '#e08a00'], ['amax', '#e08a00']].forEach(function (s) {
            if (L[s[0]] != null) h += '<line x1="0" x2="300" y1="' + Y(L[s[0]]) + '" y2="' + Y(L[s[0]]) +
                '" stroke="' + s[1] + '" stroke-width="1" stroke-dasharray="4 3" vector-effect="non-scaling-stroke"/>';
        });
        // a gap of more than 5 s in the data (bridge or arm stopped) breaks the line instead of joining the two ends
        var prev = null;
        var path = pts.filter(function (p) { return p[0] >= t0; }).map(function (p) {
            var cmd = (prev === null || p[0] - prev > 5000) ? 'M' : 'L';
            prev = p[0];
            return cmd + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1);
        }).join(' ');
        h += '<path d="' + path + '" fill="none" stroke="#305680" stroke-width="1.6" vector-effect="non-scaling-stroke"/>';
        svg.innerHTML = h;
        // 1 Dec: the scale: the value of every line, limits on the left, thresholds on the right
        var sc = '';
        [['min', 'lim', 'l'], ['max', 'lim', 'l'], ['amin', 'threshold', 'r'], ['amax', 'threshold', 'r']].forEach(function (s) {
            if (L[s[0]] != null) sc += '<span class="dts-tick ' + s[1] + ' ' + s[2] + '" style="top:' + (Y(L[s[0]]) / 70 * 100).toFixed(1) +
                '%">' + num(L[s[0]], 1) + '</span>';
        });
        if (!hasLim) [hi - pad, lo + pad].forEach(function (y) {
            sc += '<span class="dts-tick lim l" style="top:' + (Y(y) / 70 * 100).toFixed(1) + '%">' + num(y, 1) + '</span>';
        });
        box.querySelector('.dts-scale').innerHTML = sc;
    }

    function refresh() {
        if (!devId) return;
        api('/api/plugins/telemetry/DEVICE/' + devId + '/values/timeseries?keys=' + JOINTS.map(function (j) { return j[0]; }).concat(POSE, STATION).join(','))
            .then(function (last) {
                var now = Date.now(), pose = [];
                JOINTS.forEach(function (j) {
                    var p = (last[j[0]] || [])[0];
                    if (p && !isFinite(parseFloat(p.value))) p = null;   // 30 Nov: no number, no point (was NaN°)
                    var s = serie[j[0]];
                    if (p && (!s.length || p.ts > s[s.length - 1][0])) s.push([p.ts, parseFloat(p.value)]);
                    while (s.length && s[0][0] < now - WINDOW_MS) s.shift();
                    draw(j[0]);
                    if (p) lastTs = Math.max(lastTs, p.ts);
                });
                POSE.forEach(function (k) {
                    var p = (last[k] || [])[0];
                    if (p && isFinite(parseFloat(p.value))) pose.push('<span>' + k + ' <b>' + num(parseFloat(p.value), 2) + (unit[k] ? ' ' + esc(unit[k]) : '') + '</b></span>');
                });
                // 1 Dec: gripper, pump and station, if the bridge sends them (only when the value is recent)
                function v(k) { var p = (last[k] || [])[0]; return p && now - p.ts < 15000 && isFinite(parseFloat(p.value)) ? parseFloat(p.value) : null; }
                var g = v('gripper'), pu = v('pump'), st = v('station_running'), sq = v('sequence_running');
                if (g !== null) pose.push('<span class="dts-gripper ' + (g ? 'closed' : 'open') + '">gripper <b>' + (g ? 'CLOSED' : 'open') + '</b></span>');
                if (pu !== null) pose.push('<span class="dts-pump ' + (pu ? 'on' : '') + '">pump <b>' + (pu ? 'ON' : 'off') + '</b></span>');
                if (st || sq) pose.push('<span class="dts-cycle on">' + (st ? 'station <b>running</b>' : 'sequence <b>step ' + (v('sequence_step') || '') + '</b>') + '</span>');
                // 2 Dec: cycle_count and cycle_time_s are sent only when a cycle ends: their last value, with no age limit
                function ev(k) { var p = (last[k] || [])[0]; return p && isFinite(parseFloat(p.value)) ? parseFloat(p.value) : null; }
                if (ev('cycle_count') !== null && g !== null) pose.push('<span>cycles <b>' + ev('cycle_count') + '</b>' +
                    (ev('cycle_time_s') !== null ? ' · last <b>' + num(ev('cycle_time_s'), 1) + ' s</b>' : '') + '</span>');
                if (ev('gripper_grips') !== null) pose.push('<span title="grips of the gripper since the last maintenance">grips <b>' + ev('gripper_grips') + '</b></span>');   // 2 Dec
                poseBox.innerHTML = pose.join('');
                var age = (now - lastTs) / 1000;
                statusTxt.textContent = '"' + deviceName + '" · last data ' + (lastTs ? nowStr(lastTs) : '–') + (age > 10 && lastTs ? ' (still for ' + Math.round(age) + ' s)' : '');
                status.className = 'dts-state ' + (!lastTs ? 'err' : age > 10 ? 'stale' : 'ok');
            })
            .catch(function () { statusTxt.textContent = 'reading the telemetry failed'; status.className = 'dts-state err'; });
    }

    function alarms() {
        if (!devId) return;
        api('/api/alarm/DEVICE/' + devId + '?searchStatus=ANY&pageSize=8&page=0&sortProperty=createdTime&sortOrder=DESC')
            .then(function (r) {
                var lst = r.data || [];
                if (!lst.length) { alarmsBox.innerHTML = '<div class="dts-empty">No alarm.</div>'; return; }
                alarmsBox.innerHTML = '<table><tr><th>Alarm</th><th>Severity</th><th>State</th><th>Opened</th><th>Cleared</th></tr>' +
                    lst.map(function (a) {
                        var closed = a.cleared || String(a.status || '').indexOf('CLEARED') === 0;
                        return '<tr><td>' + esc(a.name || a.type) + '</td><td>' + esc(a.severity) + '</td><td class="' +
                            (closed ? 'dts-cleared">cleared' : 'dts-active">ACTIVE') + '</td><td>' + dayStr(a.startTs || a.createdTime) +
                            '</td><td>' + (closed && (a.clearTs || a.endTs) ? dayStr(a.clearTs || a.endTs) : '') + '</td></tr>';
                    }).join('') + '</table>';
            })
            .catch(function () { alarmsBox.innerHTML = '<div class="dts-empty">Reading the alarms failed.</div>'; });
    }

    function start() {
        readDT().then(function () { refresh(); alarms(); })
            .catch(function () { statusTxt.textContent = 'no twin "' + deviceName + '" yet: create it from the chat'; status.className = 'dts-state err'; });
    }
    // the DT to show is the one chosen in the chat (chat_server.py); without the chat server, the one in the settings
    var chatUrl = (settings.serverUrl || 'http://localhost:8765').replace(/\/$/, '');
    function followChat() {
        fetch(chatUrl + '/status').then(function (r) { return r.json(); }).then(function (st) {
            if (st.device && st.device !== deviceName) {
                deviceName = st.device; devId = null; lim = {}; unit = {}; lastTs = 0;
                JOINTS.forEach(function (j) { serie[j[0]] = []; });
                poseBox.innerHTML = ''; alarmsBox.innerHTML = '';
                start();
            }
        }).catch(function () {});
    }
    start();
    followChat();
    timers.push(setInterval(refresh, 1000));
    timers.push(setInterval(alarms, 5000));
    timers.push(setInterval(followChat, 5000));
    // 1 Dec: the DT is read again every 30 s, so a limit or a threshold changed from the chat shows without reloading
    timers.push(setInterval(function () {
        if (!devId) return;
        api('/api/plugins/telemetry/DEVICE/' + devId + '/values/attributes/SERVER_SCOPE').then(function (attrs) {
            var a = {};
            attrs.forEach(function (x) { a[x.key] = x.value; });
            JOINTS.forEach(function (j) {
                var k = j[0];
                lim[k] = { min: a[k + '_min'], max: a[k + '_max'], amin: a[k + '_alarm_min'], amax: a[k + '_alarm_max'] };
            });
        }).catch(function () {});
    }, 30000));
    self.dtsTimers = timers;
};

self.onResize = function () {};

self.onDestroy = function () {
    (self.dtsTimers || []).forEach(function (t) { clearInterval(t); });
};
