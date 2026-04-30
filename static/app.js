// SAPTableSync — Frontend JavaScript
(function() {
    'use strict';

    var pageTitles = {
        sync: "数据同步", tables: "表配置管理", query: "数据查询",
        config: "连接配置", clients: "客户端管理", scheduler: "定时任务", monitor: "监控面板"
    };

    // ── Navigation ──────────────────────────────────────────────────────────
    window.showPage = function(pageId) {
        document.querySelectorAll('.page').forEach(function(p) { p.classList.remove('active'); });
        document.querySelectorAll('.nav-link').forEach(function(n) { n.classList.remove('active'); });
        var page = document.getElementById('page-' + pageId);
        if (page) page.classList.add('active');
        var nav = document.querySelector('.nav-link[data-page="' + pageId + '"]');
        if (nav) nav.classList.add('active');
        var t = document.getElementById('pageTitle');
        if (t && pageTitles[pageId]) t.textContent = pageTitles[pageId];
        // Page init
        if (pageId === 'sync') { loadSyncConfigs(); loadSyncClients(); }
        if (pageId === 'tables') loadTableConfigs();
        if (pageId === 'query') loadQueryTables();
        if (pageId === 'config') loadConfig();
        if (pageId === 'clients') loadClients();
        if (pageId === 'scheduler') { loadSchedConfigs(); loadSchedClients(); loadScheduledTasks(); loadOnceConfigs(); loadOnceClients(); loadOnceTasks(); }
        if (pageId === 'monitor') loadMonitor();
    };

    // ── Utility ─────────────────────────────────────────────────────────────
    function esc(s) {
        if (s === null || s === undefined) return '';
        var d = document.createElement('div');
        d.textContent = String(s);
        return d.innerHTML;
    }

    function api(method, url, data) {
        return new Promise(function(resolve, reject) {
            var x = new XMLHttpRequest();
            x.open(method, url, true);
            x.setRequestHeader('Content-Type', 'application/json');
            x.onreadystatechange = function() {
                if (x.readyState === 4) {
                    if (x.status >= 200 && x.status < 300) {
                        try { resolve(JSON.parse(x.responseText)); } catch(e) { resolve({ raw: x.responseText }); }
                    } else {
                        try { reject(JSON.parse(x.responseText)); } catch(e) { reject({ message: x.statusText }); }
                    }
                }
            };
            x.onerror = function() { reject({ message: 'Network error' }); };
            x.send(data ? JSON.stringify(data) : null);
        });
    }

    function toast(id, msg, isErr) {
        var el = document.getElementById(id);
        if (!el) return;
        el.className = isErr ? 'msg msg-error' : 'msg msg-success';
        el.textContent = msg;
        el.style.display = 'block';
        setTimeout(function() { el.style.display = 'none'; }, 4000);
    }

    function testResult(id, msg, isErr) {
        var el = document.getElementById(id);
        if (!el) return;
        el.className = isErr ? 'test-result error' : 'test-result success';
        el.textContent = msg;
        el.style.display = 'block';
    }

    function setLoading(btn, loading) {
        if (!btn) return;
        btn.disabled = loading;
        if (!btn.dataset.orig) btn.dataset.orig = btn.textContent;
        btn.textContent = loading ? '处理中...' : btn.dataset.orig;
    }

    // ── Sync Page ───────────────────────────────────────────────────────────
    function loadSyncConfigs() {
        api('GET', '/api/table-configs').then(function(configs) {
            var sel = document.getElementById('sync-config-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">请选择表配置</option>';
            configs.forEach(function(c) {
                sel.innerHTML += '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.sap_table) + ' → ' + esc(c.target_table) + ')</option>';
            });
        });
    }

    function loadSyncClients() {
        api('GET', '/api/clients').then(function(clients) {
            var sel = document.getElementById('sync-client-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">请选择客户端</option>';
            clients.forEach(function(c) {
                sel.innerHTML += '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.ashost) + ')</option>';
            });
        });
    }

    window.doPreview = function() {
        var configId = document.getElementById('sync-config-id').value;
        var clientId = document.getElementById('sync-client-id').value;

        if (!configId || !clientId) {
            toast('sync-msg', '请选择表配置和客户端', true); return;
        }
        var params = {};

        var btn = document.getElementById('btn-preview');
        setLoading(btn, true);
        document.getElementById('btn-upload').disabled = true;
        document.getElementById('sync-result').innerHTML = '<div class="loading">正在从 SAP 获取数据...</div>';

        api('POST', '/api/sync/preview', { config_id: configId, client_id: clientId, params: params })
            .then(function(res) {
                setLoading(btn, false);
                if (res.success) {
                    window._previewData = res;
                    var c = document.getElementById('preview-count');
                    if (c) c.textContent = ' (' + res.total + ' 条, ' + res.fields.length + ' 字段)';
                    toast('sync-msg', '预览完成，共 ' + res.total + ' 条', false);
                    renderPreview(res);
                    document.getElementById('btn-upload').disabled = (res.total === 0);
                    // Show WHERE preview
                    var wc = document.getElementById('sync-where-card');
                    var wp = document.getElementById('sync-where-preview');
                    if (wc && wp && res.options_used) {
                        wc.style.display = '';
                        wp.textContent = 'RFC_READ_TABLE: ' + esc(res.sap_table) + ' → ' + esc(res.target_table) + '\n' +
                            'FIELDS: ' + res.fields.join(', ') + '\n' +
                            'OPTIONS:\n' + res.options_used.map(function(o) { return '  ' + o; }).join('\n');
                    }
                } else {
                    toast('sync-msg', res.message || '预览失败', true);
                    document.getElementById('sync-result').innerHTML = '<div class="empty">预览失败</div>';
                }
            }).catch(function(e) { setLoading(btn, false); toast('sync-msg', e.message || '请求失败', true); });
    };

    function renderPreview(res) {
        var div = document.getElementById('sync-result');
        if (!res.data || res.data.length === 0) { div.innerHTML = '<div class="empty">暂无数据</div>'; return; }
        var fields = res.fields.slice(0, 15);
        var h = '<div class="table-container"><table><thead><tr><th>#</th>';
        fields.forEach(function(f) { h += '<th>' + esc(f) + '</th>'; });
        h += '</tr></thead><tbody>';
        var max = Math.min(res.data.length, 200);
        for (var i = 0; i < max; i++) {
            h += '<tr><td>' + (i + 1) + '</td>';
            fields.forEach(function(f) { h += '<td>' + esc(res.data[i][f]) + '</td>'; });
            h += '</tr>';
        }
        h += '</tbody></table></div>';
        if (res.data.length > 200) h += '<div style="text-align:center;color:#999;padding:10px;">显示前200条，共' + res.data.length + '条</div>';
        div.innerHTML = h;
    }

    window.doUpload = function() {
        if (!window._previewData) { toast('sync-msg', '请先预览数据', true); return; }
        var configId = document.getElementById('sync-config-id').value;
        var clientId = document.getElementById('sync-client-id').value;
        var maxRows = parseInt(document.getElementById('sync-max-rows').value) || 0;
        var params = {};

        if (!confirm('确定上传？约 ' + window._previewData.total + ' 条')) return;

        api('POST', '/api/sync/upload', { config_id: configId, client_id: clientId, params: params, override_max_rows: maxRows })
            .then(function(res) {
                if (res.success && res.task_id) { window._uploadTaskId = res.task_id; openProgress(); }
                else { toast('sync-msg', res.message || '启动失败', true); }
            }).catch(function(e) { toast('sync-msg', e.message || '请求失败', true); });
    };

    function openProgress() {
        var m = document.getElementById('progress-modal');
        document.getElementById('progress-title').textContent = '上传进度';
        document.getElementById('progress-phase').textContent = 'Initializing...';
        document.getElementById('progress-bar').style.width = '0%';
        document.getElementById('progress-bar').textContent = '0%';
        document.getElementById('progress-inserted').textContent = '0';
        document.getElementById('progress-final-msg').style.display = 'none';
        document.getElementById('progress-close-btn').style.display = 'none';
        document.getElementById('progress-cancel-btn').style.display = 'inline-block';
        m.style.display = 'flex';
        pollProgress();
    }

    function pollProgress() {
        if (!window._uploadTaskId) return;
        api('GET', '/api/sync/upload/progress/' + window._uploadTaskId).then(function(t) {
            if (!t.success) return;
            var bar = document.getElementById('progress-bar');
            bar.style.width = t.progress + '%';
            bar.textContent = t.progress + '%';
            document.getElementById('progress-phase').textContent = t.phase || '';
            document.getElementById('progress-inserted').textContent = t.total_inserted || 0;
            if (t.status === 'running') { window._pollTimer = setTimeout(pollProgress, 2000); }
            else if (t.status === 'completed') { showDone(t); }
            else if (t.status === 'error') { showError(t.error || 'Unknown error'); }
            else if (t.status === 'cancelled') { showCancelled(); }
        }).catch(function() { window._pollTimer = setTimeout(pollProgress, 3000); });
    }

    function showDone(t) {
        var bar = document.getElementById('progress-bar');
        bar.style.width = '100%'; bar.textContent = '100%';
        document.getElementById('progress-phase').textContent = 'Complete!';
        var m = document.getElementById('progress-final-msg');
        m.style.display = 'block'; m.style.background = '#E8F5E9'; m.style.color = '#2E7D32';
        m.textContent = '同步完成，' + (t.total_inserted || 0) + ' 条记录';
        document.getElementById('progress-close-btn').style.display = 'inline-block';
        document.getElementById('progress-close-btn').textContent = '关闭';
        document.getElementById('progress-cancel-btn').style.display = 'none';
        window._previewData = null;
    }

    function showError(msg) {
        clearTimeout(window._pollTimer);
        document.getElementById('progress-phase').textContent = 'Error: ' + msg;
        var m = document.getElementById('progress-final-msg');
        m.style.display = 'block'; m.style.background = '#FFEBEE'; m.style.color = '#C62828';
        m.textContent = msg;
        document.getElementById('progress-close-btn').style.display = 'inline-block';
        document.getElementById('progress-cancel-btn').style.display = 'none';
    }

    function showCancelled() {
        clearTimeout(window._pollTimer);
        document.getElementById('progress-phase').textContent = '已取消';
        document.getElementById('progress-bar').style.width = '100%';
        document.getElementById('progress-bar').textContent = 'Cancelled';
        var m = document.getElementById('progress-final-msg');
        m.style.display = 'block'; m.style.background = '#f5f5f5'; m.style.color = '#666';
        m.textContent = '用户取消';
        document.getElementById('progress-close-btn').style.display = 'inline-block';
        document.getElementById('progress-cancel-btn').style.display = 'none';
    }

    function closeProgress() {
        clearTimeout(window._pollTimer);
        window._uploadTaskId = null;
        document.getElementById('progress-modal').style.display = 'none';
    }

    // ── Table Configs Page ──────────────────────────────────────────────────
    function loadTableConfigs() {
        api('GET', '/api/table-configs').then(function(configs) {
            var t = document.getElementById('tbl-body');
            if (!configs.length) { t.innerHTML = '<tr><td colspan="7" class="empty">暂无表配置</td></tr>'; return; }
            var h = '';
            configs.forEach(function(c) {
                h += '<tr>' +
                    '<td>' + esc(c.name) + '</td>' +
                    '<td>' + esc(c.sap_table) + '</td>' +
                    '<td>' + esc(c.target_table) + '</td>' +
                    '<td>' + (c.fields ? c.fields.length : 0) + '</td>' +
                    '<td>' + (c.sync_mode === 'replace' ? 'REPLACE' : 'MERGE') + '</td>' +
                    '<td>' + (c.enabled !== false ? '<span style="color:#4CAF50;">启用</span>' : '<span style="color:#999;">禁用</span>') + '</td>' +
                    '<td>' +
                    '<button class="btn-mini" data-tbl-edit="' + c.id + '">编辑</button> ' +
                    '<button class="btn-mini" data-tbl-test="' + c.id + '">测试</button> ' +
                    '<button class="btn-mini btn-danger" data-tbl-del="' + c.id + '">删除</button>' +
                    '</td></tr>';
            });
            t.innerHTML = h;
            t.querySelectorAll('[data-tbl-edit]').forEach(function(b) { b.onclick = function() { editTableConfig(b.dataset.tblEdit); }; });
            t.querySelectorAll('[data-tbl-test]').forEach(function(b) { b.onclick = function() { testTableConfig(b.dataset.tblTest); }; });
            t.querySelectorAll('[data-tbl-del]').forEach(function(b) { b.onclick = function() { delTableConfig(b.dataset.tblDel); }; });
        });
    }

    function editTableConfig(id) {
        api('GET', '/api/table-configs').then(function(configs) {
            var c = configs.find(function(x) { return x.id === id; });
            if (!c) return;
            document.getElementById('tbl-edit-id').value = c.id;
            document.getElementById('tbl-name').value = c.name || '';
            document.getElementById('tbl-sap-table').value = c.sap_table || '';
            document.getElementById('tbl-fields').value = (c.fields || []).join('\n');
            document.getElementById('tbl-where').value = c.where_template || '';
            document.getElementById('tbl-target').value = c.target_table || '';
            document.getElementById('tbl-keys').value = (c.key_fields || []).join('\n');
            document.getElementById('tbl-sync-mode').value = c.sync_mode || 'merge';
            document.getElementById('tbl-enabled').checked = c.enabled !== false;
            document.getElementById('btn-save-tbl').textContent = '保存修改';
            document.getElementById('btn-cancel-tbl').style.display = 'inline-block';
        });
    }

    function cancelTblEdit() {
        document.getElementById('tbl-edit-id').value = '';
        document.getElementById('tbl-name').value = '';
        document.getElementById('tbl-sap-table').value = '';
        document.getElementById('tbl-fields').value = '';
        document.getElementById('tbl-where').value = '';
        document.getElementById('tbl-target').value = '';
        document.getElementById('tbl-keys').value = '';
        document.getElementById('tbl-sync-mode').value = 'merge';
        document.getElementById('tbl-enabled').checked = true;
        document.getElementById('btn-save-tbl').textContent = '保存';
        document.getElementById('btn-cancel-tbl').style.display = 'none';
    }

    function saveTableConfig() {
        var id = document.getElementById('tbl-edit-id').value;
        var name = document.getElementById('tbl-name').value.trim();
        var sapTable = document.getElementById('tbl-sap-table').value.trim();
        var fields = document.getElementById('tbl-fields').value.split('\n').map(function(s) { return s.trim(); }).filter(Boolean);
        var where = document.getElementById('tbl-where').value.trim();
        var target = document.getElementById('tbl-target').value.trim();
        var keys = document.getElementById('tbl-keys').value.split('\n').map(function(s) { return s.trim(); }).filter(Boolean);
        if (!name || !sapTable || !fields.length || !target) { toast('tbl-msg', '请填写所有必填字段', true); return; }
        var data = { name: name, sap_table: sapTable, fields: fields, where_template: where, target_table: target, key_fields: keys, sync_mode: document.getElementById('tbl-sync-mode').value, enabled: document.getElementById('tbl-enabled').checked };
        var method = id ? 'PUT' : 'POST';
        var url = id ? '/api/table-configs/' + id : '/api/table-configs';
        api(method, url, data).then(function(res) {
            if (res.success) { toast('tbl-msg', '保存成功', false); cancelTblEdit(); loadTableConfigs(); loadSyncConfigs(); }
            else { toast('tbl-msg', res.message || '保存失败', true); }
        }).catch(function(e) { toast('tbl-msg', e.detail || e.message || '请求失败', true); });
    }

    function testTableConfig(id) {
        testResult('tbl-msg', '正在测试...', false);
        api('POST', '/api/table-configs/' + id + '/test').then(function(res) {
            if (res.success) {
                toast('tbl-msg', res.message, false);
            } else {
                toast('tbl-msg', res.message || '测试失败', true);
            }
        }).catch(function(e) { toast('tbl-msg', e.message || '请求失败', true); });
    }

    function delTableConfig(id) {
        if (!confirm('确定删除此表配置？')) return;
        api('DELETE', '/api/table-configs/' + id).then(function(res) {
            if (res.success) { toast('tbl-msg', '删除成功', false); loadTableConfigs(); loadSyncConfigs(); }
            else { toast('tbl-msg', res.message || '删除失败', true); }
        });
    }

    // ── Query Page ──────────────────────────────────────────────────────────
    window._gQueryData = null;

    function loadQueryTables() {
        api('GET', '/api/query/tables').then(function(tables) {
            var sel = document.getElementById('query-table');
            sel.innerHTML = '<option value="">请选择表</option>';
            tables.forEach(function(t) { sel.innerHTML += '<option value="' + t.target_table + '" data-fields="' + esc(JSON.stringify(t.fields)) + '">' + esc(t.name) + ' (' + esc(t.target_table) + ')</option>'; });
        });
    }

    window.onQueryTableChange = function() {
        var sel = document.getElementById('query-table');
        var opt = sel.options[sel.selectedIndex];
        var row = document.getElementById('query-fields-row');
        if (!opt || !opt.dataset.fields) { row.innerHTML = ''; return; }
        var fields = JSON.parse(opt.dataset.fields);
        var h = '';
        fields.forEach(function(f) {
            h += '<div class="qf-group"><label>' + esc(f) + '</label><input type="text" id="q-' + f + '" placeholder="= 或 *关键字* 或 >=值"></div>';
        });
        row.innerHTML = h;
        document.getElementById('btn-query-export').disabled = true;
    };

    function buildQueryParams() {
        var p = { table: document.getElementById('query-table').value };
        document.querySelectorAll('#query-fields-row input').forEach(function(inp) {
            var v = inp.value.trim();
            if (v) p[inp.id.replace('q-', '')] = v;
        });
        return p;
    }

    function doQuery() {
        var table = document.getElementById('query-table').value;
        if (!table) { toast('query-msg', '请选择表', true); return; }
        var params = buildQueryParams();
        var qs = new URLSearchParams(params).toString();
        var btn = document.getElementById('btn-query');
        setLoading(btn, true);
        document.getElementById('query-result').innerHTML = '<div class="loading">查询中...</div>';
        api('GET', '/api/query/data?' + qs).then(function(res) {
            setLoading(btn, false);
            if (res.success) {
                window._gQueryData = res;
                document.getElementById('query-count').textContent = ' (' + res.total + ' 条)';
                renderQueryResult(res);
                document.getElementById('btn-query-export').disabled = (res.total === 0);
                toast('query-msg', '查询完成，' + res.total + ' 条', false);
            } else {
                toast('query-msg', res.message || '查询失败', true);
            }
        }).catch(function(e) { setLoading(btn, false); toast('query-msg', e.message || '请求失败', true); });
    }

    function renderQueryResult(res) {
        var div = document.getElementById('query-result');
        if (!res.data || !res.data.length) { div.innerHTML = '<div class="empty">暂无数据</div>'; return; }
        var cols = res.columns || Object.keys(res.data[0]);
        var h = '<div class="table-container"><table><thead><tr><th>#</th>';
        cols.forEach(function(c) { h += '<th>' + esc(c) + '</th>'; });
        h += '</tr></thead><tbody>';
        var max = Math.min(res.data.length, 500);
        for (var i = 0; i < max; i++) {
            h += '<tr><td>' + (i + 1) + '</td>';
            cols.forEach(function(c) { h += '<td>' + esc(res.data[i][c]) + '</td>'; });
            h += '</tr>';
        }
        h += '</tbody></table></div>';
        if (res.data.length > 500) h += '<div style="text-align:center;color:#999;padding:10px;">显示前500条，共' + res.data.length + '条</div>';
        div.innerHTML = h;
    }

    function doExportExcel() {
        var params = buildQueryParams();
        var qs = new URLSearchParams(params).toString();
        var btn = document.getElementById('btn-query-export');
        setLoading(btn, true);
        var x = new XMLHttpRequest();
        x.open('GET', '/api/query/export?' + qs, true);
        x.responseType = 'blob';
        x.onload = function() {
            setLoading(btn, false);
            if (x.status === 200) {
                var b = new Blob([x.response], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
                var a = document.createElement('a');
                a.href = URL.createObjectURL(b);
                a.download = params.table + '_' + new Date().toISOString().slice(0,10) + '.xlsx';
                a.click();
                URL.revokeObjectURL(a.href);
                toast('query-msg', '导出成功', false);
            } else { toast('query-msg', '导出失败: ' + x.status, true); }
        };
        x.send();
    }

    function clearQuery() {
        document.querySelectorAll('#query-fields-row input').forEach(function(i) { i.value = ''; });
        document.getElementById('query-result').innerHTML = '<div class="empty">请输入条件查询</div>';
        document.getElementById('query-count').textContent = '';
        document.getElementById('btn-query-export').disabled = true;
    }

    // ── Config Page ─────────────────────────────────────────────────────────
    function loadConfig() {
        api('GET', '/api/config').then(function(cfg) {
            if (cfg.sap) {
                document.getElementById('cfg-ashost').value = cfg.sap.ashost || '';
                document.getElementById('cfg-sysnr').value = cfg.sap.sysnr || '';
                document.getElementById('cfg-client-num').value = cfg.sap.client || '';
                document.getElementById('cfg-user').value = cfg.sap.user || '';
                document.getElementById('cfg-passwd').value = cfg.sap.passwd || '';
                document.getElementById('cfg-lang').value = cfg.sap.lang || 'ZH';
            }
            if (cfg.db) {
                document.getElementById('cfg-dbhost').value = cfg.db.server || '';
                document.getElementById('cfg-dbname').value = cfg.db.database || '';
                document.getElementById('cfg-dbuid').value = cfg.db.uid || '';
                document.getElementById('cfg-dbpwd').value = cfg.db.pwd || '';
            }
        });
    }

    function saveSAPConfig() {
        api('POST', '/api/config', { sap: {
            ashost: document.getElementById('cfg-ashost').value.trim(),
            sysnr: document.getElementById('cfg-sysnr').value.trim(),
            client: document.getElementById('cfg-client-num').value.trim(),
            user: document.getElementById('cfg-user').value.trim(),
            passwd: document.getElementById('cfg-passwd').value,
            lang: document.getElementById('cfg-lang').value.trim()
        }}).then(function(r) { toast('config-msg', r.success ? '已保存' : (r.message||'失败'), !r.success); });
    }

    function testSAPConfig() {
        var btn = document.getElementById('btn-test-sap'); setLoading(btn, true);
        testResult('sap-test-result', '正在测试...', false);
        api('POST', '/api/config/test/sap', {
            ashost: document.getElementById('cfg-ashost').value.trim(),
            sysnr: document.getElementById('cfg-sysnr').value.trim(),
            client: document.getElementById('cfg-client-num').value.trim(),
            user: document.getElementById('cfg-user').value.trim(),
            passwd: document.getElementById('cfg-passwd').value,
            lang: document.getElementById('cfg-lang').value.trim()
        }).then(function(r) { setLoading(btn, false); testResult('sap-test-result', r.message || (r.success?'成功':'失败'), !r.success); })
          .catch(function(e) { setLoading(btn, false); testResult('sap-test-result', e.message, true); });
    }

    function saveDBConfig() {
        api('POST', '/api/config', { db: {
            server: document.getElementById('cfg-dbhost').value.trim(),
            database: document.getElementById('cfg-dbname').value.trim(),
            uid: document.getElementById('cfg-dbuid').value.trim(),
            pwd: document.getElementById('cfg-dbpwd').value,
            driver: 'SQL Server'
        }}).then(function(r) { toast('config-msg', r.success ? '已保存' : (r.message||'失败'), !r.success); });
    }

    function testDBConfig() {
        var btn = document.getElementById('btn-test-db'); setLoading(btn, true);
        testResult('db-test-result', '正在测试...', false);
        api('POST', '/api/config/test/db', {
            server: document.getElementById('cfg-dbhost').value.trim(),
            database: document.getElementById('cfg-dbname').value.trim(),
            uid: document.getElementById('cfg-dbuid').value.trim(),
            pwd: document.getElementById('cfg-dbpwd').value,
            driver: 'SQL Server'
        }).then(function(r) { setLoading(btn, false); testResult('db-test-result', r.message || (r.success?'成功':'失败'), !r.success); })
          .catch(function(e) { setLoading(btn, false); testResult('db-test-result', e.message, true); });
    }

    // ── Clients Page ────────────────────────────────────────────────────────
    function loadClients() {
        api('GET', '/api/clients').then(function(clients) {
            var t = document.getElementById('clients-body');
            if (!clients.length) { t.innerHTML = '<tr><td colspan="6" class="empty">暂无客户端</td></tr>'; return; }
            var h = '';
            clients.forEach(function(c) {
                h += '<tr>' +
                    '<td>' + esc(c.name) + '</td><td>' + esc(c.ashost) + '</td><td>' + esc(c.client) + '</td><td>' + esc(c.user) + '</td>' +
                    '<td>' + (c.enabled ? '<span class="status-dot green"></span>启用' : '<span class="status-dot red"></span>停用') + '</td>' +
                    '<td><button class="btn-mini" data-cli-edit="'+c.id+'">编辑</button> <button class="btn-mini" data-cli-test="'+c.id+'">测试</button> <button class="btn-mini btn-danger" data-cli-del="'+c.id+'">删除</button></td></tr>';
            });
            t.innerHTML = h;
            t.querySelectorAll('[data-cli-edit]').forEach(function(b) { b.onclick = function() { editClient(b.dataset.cliEdit); }; });
            t.querySelectorAll('[data-cli-test]').forEach(function(b) { b.onclick = function() { testClient(b.dataset.cliTest); }; });
            t.querySelectorAll('[data-cli-del]').forEach(function(b) { b.onclick = function() { delClient(b.dataset.cliDel); }; });
        });
    }

    function editClient(id) {
        api('GET', '/api/clients').then(function(clients) {
            var c = clients.find(function(x) { return x.id === id; });
            if (!c) return;
            document.getElementById('client-edit-id').value = c.id;
            document.getElementById('client-name').value = c.name || '';
            document.getElementById('client-num').value = c.client || '200';
            document.getElementById('client-user').value = c.user || '';
            document.getElementById('client-passwd').value = (c.passwd === '******' ? '' : (c.passwd || ''));
            document.getElementById('client-ashost').value = c.ashost || '';
            document.getElementById('client-sysnr').value = c.sysnr || '00';
            document.getElementById('client-lang').value = c.lang || 'ZH';
            document.getElementById('btn-add-client').textContent = '保存修改';
            document.getElementById('btn-cancel-client').style.display = 'inline-block';
        });
    }

    function cancelClientEdit() {
        document.getElementById('client-edit-id').value = '';
        document.getElementById('client-name').value = ''; document.getElementById('client-num').value = '200';
        document.getElementById('client-user').value = 'HT035'; document.getElementById('client-passwd').value = '';
        document.getElementById('client-ashost').value = ''; document.getElementById('client-sysnr').value = '00';
        document.getElementById('client-lang').value = 'ZH';
        document.getElementById('btn-add-client').textContent = '添加';
        document.getElementById('btn-cancel-client').style.display = 'none';
    }

    function addOrUpdateClient() {
        var id = document.getElementById('client-edit-id').value;
        var data = {
            name: document.getElementById('client-name').value.trim(),
            client: document.getElementById('client-num').value.trim(),
            user: document.getElementById('client-user').value.trim(),
            passwd: document.getElementById('client-passwd').value,
            ashost: document.getElementById('client-ashost').value.trim(),
            sysnr: document.getElementById('client-sysnr').value.trim(),
            lang: document.getElementById('client-lang').value.trim() || 'ZH',
            enabled: true
        };
        if (!data.name) { toast('client-msg', '请输入名称', true); return; }
        api(id ? 'PUT' : 'POST', id ? '/api/clients/' + id : '/api/clients', data).then(function(r) {
            if (r.success) { toast('client-msg', '保存成功', false); cancelClientEdit(); loadClients(); loadSyncClients(); }
            else { toast('client-msg', r.message || '失败', true); }
        }).catch(function(e) { toast('client-msg', e.message || '失败', true); });
    }

    function testClient(id) { api('POST', '/api/clients/' + id + '/test').then(function(r) { alert(r.success ? '成功: '+r.message : '失败: '+r.message); }); }
    function delClient(id) { if (!confirm('确定删除？')) return; api('DELETE', '/api/clients/' + id).then(function(r) { if (r.success) { toast('client-msg', '已删除', false); loadClients(); } }); }

    // ── Scheduler Page ──────────────────────────────────────────────────────
    function loadSchedConfigs() { loadSelect('/api/table-configs', 'sched-config-id'); }
    function loadSchedClients() { loadSelect('/api/clients', 'sched-client-id'); }
    function loadOnceConfigs() { loadSelect('/api/table-configs', 'once-config-id'); }
    function loadOnceClients() { loadSelect('/api/clients', 'once-client-id'); }

    function loadSelect(url, elId) {
        api('GET', url).then(function(items) {
            var sel = document.getElementById(elId); if (!sel) return;
            sel.innerHTML = '<option value="">请选择</option>';
            items.forEach(function(item) {
                var label = item.name || item.target_table || item.id || '';
                var detail = item.ashost || item.sap_table || '';
                sel.innerHTML += '<option value="' + (item.id || item.target_table) + '">' + esc(label) + (detail ? ' (' + esc(detail) + ')' : '') + '</option>';
            });
        });
    }

    function loadScheduledTasks() {
        api('GET', '/api/scheduled-tasks').then(function(tasks) {
            var t = document.getElementById('sched-body');
            if (!tasks.length) { t.innerHTML = '<tr><td colspan="7" class="empty">暂无定时任务</td></tr>'; return; }
            t.innerHTML = '';
            tasks.forEach(function(task) {
                var freq = task.schedule_type === 'daily' ? '每天' : (task.schedule_type === 'weekly' ? '每周' + wday(task.week_day) : '每月' + task.day_of_month + '日');
                var time = pad(task.hour||2) + ':' + pad(task.minute||0);
                var next = task.next_run ? task.next_run.replace('T',' ').substring(0,19) : '-';
                var tr = document.createElement('tr');
                tr.innerHTML = '<td>'+esc(task.name)+'</td><td>'+freq+'</td><td>'+time+'</td><td>'+esc(task.client_id)+'</td><td style="font-size:12px;">'+next+'</td><td>'+(task.enabled!==false?'<span style="color:#4CAF50;">启用</span>':'<span style="color:#999;">禁用</span>')+'</td><td></td>';
                var ops = tr.cells[6];
                addBtn(ops, '执行', function() { runSched(task.id); });
                addBtn(ops, '编辑', function() { editSched(task.id); });
                addBtn(ops, '日志', function() { viewSchedLogs(task.id); });
                addBtn(ops, '删除', function() { delSched(task.id); }, true);
                t.appendChild(tr);
            });
        });
    }

    function addBtn(parent, text, fn, danger) {
        var b = document.createElement('button');
        b.className = 'btn-mini' + (danger ? ' btn-danger' : '');
        b.textContent = text; b.onclick = fn; b.style.marginRight = '3px';
        parent.appendChild(b);
    }

    function wday(d) { var m = {mon:'一',tue:'二',wed:'三',thu:'四',fri:'五',sat:'六',sun:'日'}; return m[d] || d || ''; }
    function pad(n) { return String(n).padStart(2, '0'); }

    function runSched(id) {
        if (!confirm('立即执行？')) return;
        api('POST', '/api/scheduled-tasks/' + id + '/run').then(function(r) { toast('sched-msg', r.success ? '已提交' : '失败', !r.success); });
    }

    function editSched(id) {
        api('GET', '/api/scheduled-tasks').then(function(tasks) {
            var t = tasks.find(function(x) { return x.id === id; }); if (!t) return;
            document.getElementById('sched-edit-id').value = t.id;
            document.getElementById('sched-name').value = t.name || '';
            document.getElementById('sched-config-id').value = t.config_id || '';
            document.getElementById('sched-client-id').value = t.client_id || '';
            document.getElementById('sched-type').value = t.schedule_type || 'daily';
            document.getElementById('sched-hour').value = t.hour || 2;
            document.getElementById('sched-minute').value = t.minute || 0;
            document.getElementById('sched-weekday').value = t.week_day || 'mon';
            document.getElementById('sched-monthday').value = t.day_of_month || 1;
            document.getElementById('sched-enabled').checked = t.enabled !== false;
            toggleSchedFields();
            document.getElementById('btn-save-sched').textContent = '保存修改';
            document.getElementById('btn-cancel-sched').style.display = 'inline-block';
        });
    }

    function toggleSchedFields() {
        var t = document.getElementById('sched-type').value;
        document.getElementById('sched-week-row').style.display = t === 'weekly' ? '' : 'none';
        document.getElementById('sched-month-row').style.display = t === 'monthly' ? '' : 'none';
    }

    function cancelSchedEdit() {
        document.getElementById('sched-edit-id').value = '';
        document.getElementById('sched-name').value = '';
        document.getElementById('btn-save-sched').textContent = '保存';
        document.getElementById('btn-cancel-sched').style.display = 'none';
    }

    function saveSched() {
        var id = document.getElementById('sched-edit-id').value;
        var configId = document.getElementById('sched-config-id').value;
        var clientId = document.getElementById('sched-client-id').value;
        if (!document.getElementById('sched-name').value.trim() || !configId || !clientId) { toast('sched-msg', '请填写必填字段', true); return; }
        var payload = {
            name: document.getElementById('sched-name').value.trim(),
            config_id: configId, client_id: clientId,
            params: {},
            schedule_type: document.getElementById('sched-type').value,
            hour: parseInt(document.getElementById('sched-hour').value) || 2,
            minute: parseInt(document.getElementById('sched-minute').value) || 0,
            week_day: document.getElementById('sched-weekday').value,
            day_of_month: parseInt(document.getElementById('sched-monthday').value) || 1,
            start_days_ago: 1,
            end_days_ago: 0,
            enabled: document.getElementById('sched-enabled').checked
        };
        api(id ? 'PUT' : 'POST', id ? '/api/scheduled-tasks/' + id : '/api/scheduled-tasks', payload)
            .then(function(r) { toast('sched-msg', '保存成功', false); cancelSchedEdit(); loadScheduledTasks(); })
            .catch(function(e) { toast('sched-msg', e.detail || '保存失败', true); });
    }

    function delSched(id) { if (!confirm('确定删除？')) return; api('DELETE', '/api/scheduled-tasks/'+id).then(function() { toast('sched-msg','已删除',false); loadScheduledTasks(); }); }

    function viewSchedLogs(id) {
        var m = document.getElementById('sched-log-modal');
        var t = document.getElementById('sched-log-body');
        m.style.display = 'flex';
        t.innerHTML = '<tr><td colspan="4" class="empty">加载中...</td></tr>';
        api('GET', '/api/scheduled-tasks/' + id + '/logs').then(function(logs) {
            if (!logs.length) { t.innerHTML = '<tr><td colspan="4" class="empty">暂无</td></tr>'; return; }
            var h = '';
            logs.forEach(function(l) {
                h += '<tr><td>'+esc(l.run_time||'')+'</td><td>'+(l.success?'<span style="color:#4CAF50;">成功</span>':'<span style="color:#f44336;">失败</span>')+'</td><td>'+(l.records||0)+'</td><td style="font-size:12px;">'+esc(l.message||'')+'</td></tr>';
            });
            t.innerHTML = h;
        });
    }

    function loadOnceTasks() {
        api('GET', '/api/tasks/once').then(function(tasks) {
            var t = document.getElementById('once-body');
            if (!tasks.length) { t.innerHTML = '<tr><td colspan="5" class="empty">暂无</td></tr>'; return; }
            var h = '';
            tasks.forEach(function(task) {
                var st = task.status || 'pending';
                var lbl = st === 'running' ? '<span style="color:#ffa000;">执行中</span>' : st === 'completed' ? '<span style="color:#52c41a;">已完成</span>' : st === 'error' ? '<span style="color:#f44336;">失败</span>' : st === 'cancelled' ? '<span style="color:#999;">已取消</span>' : '<span style="color:#1976D2;">待执行</span>';
                var cancel = (st === 'pending') ? '<button class="btn-mini btn-danger" data-once-cancel="'+task.id+'">取消</button>' : '';
                h += '<tr><td>'+esc(task.name)+'</td><td>'+esc(task.client_name||'')+'</td><td>'+esc(task.run_datetime||'')+'</td><td>'+lbl+'</td><td>'+cancel+'</td></tr>';
            });
            t.innerHTML = h;
            t.querySelectorAll('[data-once-cancel]').forEach(function(b) { b.onclick = function() { cancelOnce(b.dataset.onceCancel); }; });
        });
    }

    function cancelOnce(id) {
        if (!confirm('取消此任务？')) return;
        api('DELETE', '/api/tasks/once/' + id).then(function(r) { toast('once-msg', r.success ? '已取消' : '失败', !r.success); loadOnceTasks(); });
    }

    function submitOnce() {
        var name = document.getElementById('once-name').value.trim();
        var configId = document.getElementById('once-config-id').value;
        var clientId = document.getElementById('once-client-id').value;
        var runDate = document.getElementById('once-run-date').value;
        var hh = document.getElementById('once-run-hour').value;
        var mm = document.getElementById('once-run-minute').value;
        if (!name || !configId || !clientId || !runDate) { toast('once-msg', '请填写所有字段', true); return; }
        var runDt = runDate + ' ' + pad(hh) + ':' + pad(mm) + ':00';
        api('POST', '/api/tasks/once', {
            name: name, config_id: configId, client_id: clientId,
            params: {},
            run_datetime: runDt
        }).then(function(r) {
            if (r.success) { toast('once-msg', '已提交, ' + runDt + ' 执行', false); loadOnceTasks(); }
            else { toast('once-msg', r.message || '失败', true); }
        }).catch(function(e) { toast('once-msg', e.message || '失败', true); });
    }

    // ── Monitor Page ────────────────────────────────────────────────────────
    function loadMonitor() {
        api('GET', '/api/sync/logs?limit=50').then(function(logs) {
            document.getElementById('stat-total').textContent = logs.length;
            var succ = 0, fail = 0, recs = 0;
            var h = '';
            logs.forEach(function(l) {
                if (l.status === 'success') succ++; else fail++;
                recs += l.records || 0;
                h += '<tr><td>'+esc(l.time)+'</td><td>'+esc(l.client_name||'')+'</td><td>'+esc(l.table||'')+'</td><td>'+esc(l.records||0)+'</td><td>'+(l.status==='success'?'<span style="color:#4CAF50;">成功</span>':'<span style="color:#f44336;">失败</span>')+'</td></tr>';
            });
            document.getElementById('stat-success').textContent = succ;
            document.getElementById('stat-fail').textContent = fail;
            document.getElementById('stat-records').textContent = recs;
            document.getElementById('log-body').innerHTML = h || '<tr><td colspan="5" class="empty">暂无</td></tr>';
        });
    }

    // ── Init ────────────────────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', function() {
        // Nav
        document.querySelectorAll('.nav-link').forEach(function(n) {
            n.addEventListener('click', function(e) { e.preventDefault(); showPage(this.dataset.page); });
        });

        // Sync
        document.getElementById('btn-preview').addEventListener('click', doPreview);
        document.getElementById('btn-upload').addEventListener('click', doUpload);
        document.getElementById('sync-advanced-toggle').addEventListener('click', function() {
            var b = document.getElementById('sync-advanced-body');
            b.classList.toggle('open');
            this.textContent = b.classList.contains('open') ? '▾ 高级选项' : '▸ 高级选项';
        });

        // Table Configs
        document.getElementById('btn-save-tbl').addEventListener('click', saveTableConfig);
        document.getElementById('btn-cancel-tbl').addEventListener('click', cancelTblEdit);

        // Query
        document.getElementById('query-table').addEventListener('change', onQueryTableChange);
        document.getElementById('btn-query').addEventListener('click', doQuery);
        document.getElementById('btn-query-export').addEventListener('click', doExportExcel);
        document.getElementById('btn-query-clear').addEventListener('click', clearQuery);

        // Config
        document.getElementById('btn-save-sap').addEventListener('click', saveSAPConfig);
        document.getElementById('btn-test-sap').addEventListener('click', testSAPConfig);
        document.getElementById('btn-save-db').addEventListener('click', saveDBConfig);
        document.getElementById('btn-test-db').addEventListener('click', testDBConfig);

        // Clients
        document.getElementById('btn-add-client').addEventListener('click', addOrUpdateClient);
        document.getElementById('btn-cancel-client').addEventListener('click', cancelClientEdit);

        // Scheduler
        document.getElementById('sched-type').addEventListener('change', toggleSchedFields);
        document.getElementById('btn-save-sched').addEventListener('click', saveSched);
        document.getElementById('btn-cancel-sched').addEventListener('click', cancelSchedEdit);
        document.getElementById('btn-once-submit').addEventListener('click', submitOnce);
        document.getElementById('btn-refresh-once').addEventListener('click', loadOnceTasks);

        // Progress modal
        document.getElementById('progress-close-btn').addEventListener('click', closeProgress);
        document.getElementById('progress-cancel-btn').addEventListener('click', function() {
            if (!window._uploadTaskId) return;
            if (!confirm('确定取消？')) return;
            api('DELETE', '/api/sync/upload/' + window._uploadTaskId).then(function(r) {
                toast('sync-msg', r.success ? '取消请求已发送' : '取消失败', !r.success);
            });
        });

        // Init
        loadSyncConfigs(); loadSyncClients(); loadConfig();
    });
})();
