// SAPTableSync — Frontend JavaScript
(function() {
    'use strict';

    // ── C3 auth gate ──────────────────────────────────────────────────────────
    // On load, verify session with the backend. If 401, redirect to login.
    // (Runs synchronously-XHR-style so we block the rest of the init until we
    // know whether the user is allowed in.)
    (function authGate() {
        var x = new XMLHttpRequest();
        x.open('GET', '/api/auth/me', false);  // synchronous
        x.withCredentials = true;
        x.send();
        if (x.status !== 200) {
            // Not logged in — bounce to login page
            var here = window.location.pathname;
            if (here !== '/login.html' && here !== '/static/login.html') {
                window.location.replace('/login.html');
                return;  // Stop executing the rest of the IIFE
            }
        }
    })();

    var pageTitles = {
        sync: "数据同步", tables: "表配置管理", query: "数据查询",
        config: "连接配置", clients: "客户端管理", scheduler: "定时任务", monitor: "监控面板", rfc: "通用RFC"
    };

    // ── Navigation ──────────────────────────────────────────────────────────
    window.showPage = function(pageId) {
        document.querySelectorAll('.page').forEach(function(p) { p.classList.remove('active'); });
        document.querySelectorAll('.nav-link').forEach(function(n) { n.classList.remove('active'); });
        var page = document.getElementById('page-' + pageId);
        if (page) page.classList.add('active');
        // Close RFC config modal when switching pages (prevents overlay blocking)
        var modal = document.getElementById('rfc-config-modal');
        if (modal) modal.style.display = 'none';
        // Close progress modal when switching pages
        var pm = document.getElementById('progress-modal');
        if (pm) pm.style.display = 'none';
        var nav = document.querySelector('.nav-link[data-page="' + pageId + '"]');
        if (nav) nav.classList.add('active');
        var t = document.getElementById('pageTitle');
        if (t && pageTitles[pageId]) t.textContent = pageTitles[pageId];
        // Page init
        if (pageId === 'sync') { loadSyncConfigs(); loadSyncClients(); }
        if (pageId === 'tables') { loadTableConfigs(); loadTblFieldClients(); loadTblExecuteConfigs(); }
        if (pageId === 'query') loadQueryTables();
        if (pageId === 'config') loadConfig();
        if (pageId === 'clients') loadClients();
        if (pageId === 'scheduler') { loadSchedConfigs(); loadSchedClients(); loadScheduledTasks(); loadOnceConfigs(); loadOnceClients(); loadOnceTasks(); }
        if (pageId === 'monitor') loadMonitor();
        if (pageId === 'rfc') { if (typeof loadRfcPage === 'function') loadRfcPage(); loadRfcTasks(); }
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
                    } else if (x.status === 401) {
                        // C3 — session expired or not logged in. Kick to login page.
                        if (window.location.pathname !== '/login.html' &&
                            window.location.pathname !== '/static/login.html') {
                            window.location.replace('/login.html');
                        }
                        reject({ message: 'Not authenticated', status: 401 });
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
            window._syncTableConfigs = configs || [];
            var sel = document.getElementById('sync-config-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">请选择表配置</option>';
            configs.forEach(function(c) {
                sel.innerHTML += '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.sap_table) + ' → ' + esc(c.target_table) + ')</option>';
            });
            renderSyncParamInputs();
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
        var params = collectSyncParams();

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
        var fdesc = s.field_descriptions || {};
        fields.forEach(function(f) { var d = fdesc[f] || ''; h += '<th>' + esc(f) + (d ? ' ' + esc(d) : '') + '</th>'; });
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
        var params = collectSyncParams();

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
            // C6 — show "processed" (canonical), fall back to legacy total_inserted
            var processed = t.total_processed != null ? t.total_processed : (t.total_inserted || 0);
            document.getElementById('progress-inserted').textContent = processed;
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
        // C6 — mode-aware final message. The backend sets t.result.message
        // with a mode-specific string; prefer it. Fall back to a manual one.
        var mode = t.mode || 'merge';
        var processed = t.total_processed != null ? t.total_processed : (t.total_inserted || 0);
        var msg;
        if (t.result && t.result.message) {
            msg = t.result.message;
        } else if (mode === 'replace') {
            msg = '替换完成：删除 ' + (t.total_deleted || 0) + ' 条，插入 ' + (t.total_inserted || 0) + ' 条';
        } else {
            msg = '同步完成：处理 ' + processed + ' 条记录（merge 模式，插入+更新合计）';
        }
        m.textContent = msg;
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

    // ── Table Configs Page enhancements ──────────────────────────────────────

    // Field picker state
    window._tblFieldPicker = { allFields: [], selected: {} };
    window._tblWhereRows = [];

    // Load clients into field-discovery dropdown
    function loadTblFieldClients() {
        api('GET', '/api/clients').then(function(clients) {
            var sel = document.getElementById('tbl-field-client-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">-- 选择客户端 --</option>';
            clients.forEach(function(c) {
                sel.innerHTML += '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.ashost) + ')</option>';
            });
        });
    }

    // Fetch SAP table fields
    function fetchSapFields() {
        var clientId = document.getElementById('tbl-field-client-id').value;
        var sapTable = document.getElementById('tbl-sap-table').value.trim().toUpperCase();
        if (!clientId) { toast('tbl-msg', '请先选择客户端', true); return; }
        if (!sapTable) { toast('tbl-msg', '请输入SAP表名', true); return; }
        var btn = document.getElementById('btn-fetch-sap-fields');
        setLoading(btn, true);
        api('POST', '/api/table-fields/discover', { client_id: clientId, sap_table: sapTable }).then(function(res) {
            setLoading(btn, false);
            if (!res.success) { toast('tbl-msg', res.message || '获取失败', true); return; }
            window._tblFieldPicker.allFields = res.fields || [];
            if (res.fields && res.fields.length > 0) { console.log('[fetchSapFields] sample field:', JSON.stringify(res.fields[0])); }
            window._tblFieldPicker.selected = {};
            var entered = (document.getElementById('tbl-fields').value || '').split('\n').map(function(s){return s.trim().toUpperCase();}).filter(Boolean);
            entered.forEach(function(f){ window._tblFieldPicker.selected[f] = true; });
            document.getElementById('tbl-field-search').value = '';
            renderFieldPicker();
            document.getElementById('tbl-field-picker').style.display = '';
            toast('tbl-msg', '共 ' + window._tblFieldPicker.allFields.length + ' 个字段', false);
        }).catch(function(e) { setLoading(btn, false); toast('tbl-msg', e.message || '请求失败', true); });
    }

    function getFieldName(f) {
        var n = f.FIELDNAME || f.fieldname || f.FieldName || f.FIELDNM || f.fieldnm || f.column_name || f.COLUMN_NAME || f.fieldName || f.field_name || f.name || f.Name || '';
        if (!n) {
            for (var k in f) {
                if (k.toUpperCase().indexOf('FIELD') >= 0 || k.toUpperCase().indexOf('COLUMN') >= 0) {
                    n = f[k]; break;
                }
            }
        }
        return String(n);
    }
    function getFieldDesc(f)  { return f.DESCRIPTION || f.description || f.SCRTEXT_L || f.SCRTEXT_M || f.SCRTEXT_S || ''; }
    function getFieldType(f) { return f.TYPE || f.type || f.DATATYPE || f.data_type || ''; }
    function getFieldLen(f)  { return f.LENGTH || f.length || f.INTLENGTH || f.int_length || ''; }

    // Render field picker grid
    function renderFieldPicker() {
        var fp = window._tblFieldPicker;
        var list = document.getElementById('tbl-field-list');
        if (!list) return;
        var search = (document.getElementById('tbl-field-search')||{}).value||'';
        var regex = search ? new RegExp(search.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i') : null;
        var count = 0;
        var html = '';
        fp.allFields.forEach(function(f) {
            var name = getFieldName(f);
            var desc = getFieldDesc(f);
            if (regex && !regex.test(name) && !regex.test(desc)) return;
            count++;
            var upper = name.toUpperCase();
            var chk = fp.selected[upper] ? 'checked' : '';
            var bg = chk ? 'background:#e3f2fd;' : '';
            html += '<label style="display:block;padding:2px 4px;border-radius:3px;font-size:12px;cursor:pointer;' + bg + '" title="' + esc(name) + (desc?' - '+esc(desc):'') + '">' +
                '<input type="checkbox" data-field="' + esc(name) + '" style="cursor:pointer;vertical-align:middle;" ' + chk + '> ' +
                '<b>' + esc(name) + '</b>' + (desc ? ' <span style="font-size:11px;color:#666;">' + esc(desc) + '</span>' : '') + '</label>';
        });
        list.innerHTML = html || '<div style="padding:12px;color:#999;font-size:12px;">无匹配字段</div>';
        document.getElementById('tbl-field-count').textContent = '已选 ' + Object.keys(fp.selected).length + ' / ' + fp.allFields.length + ' 个（显示' + count + '）';
        list.querySelectorAll('input[type=checkbox]').forEach(function(cb) {
            cb.addEventListener('change', function() {
                var fn = cb.dataset.field.toUpperCase();
                if (cb.checked) { fp.selected[fn] = true; } else { delete fp.selected[fn]; }
                syncFieldsToTextarea();
                renderFieldPicker();
            });
        });
    }

    // Sync selected fields -> textarea
    function syncFieldsToTextarea() {
        var fp = window._tblFieldPicker;
        var sel = Object.keys(fp.selected).sort();
        document.getElementById('tbl-fields').value = sel.join('\n');
        document.getElementById('tbl-field-count').textContent = '已选 ' + sel.length + ' / ' + fp.allFields.length + ' 个';
    }

    // Select visible fields
    function selectVisibleFields() {
        var fp = window._tblFieldPicker;
        var search = (document.getElementById('tbl-field-search')||{}).value||'';
        var regex = search ? new RegExp(search.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i') : null;
        fp.allFields.forEach(function(f) {
            var name = getFieldName(f).toUpperCase();
            if (!regex || regex.test(name) || regex.test(getFieldType(f))) { fp.selected[name] = true; }
        });
        renderFieldPicker();
        syncFieldsToTextarea();
    }

    // Clear all selected fields
    function clearFieldSelection() {
        window._tblFieldPicker.selected = {};
        renderFieldPicker();
        syncFieldsToTextarea();
    }

    // ── WHERE Condition Builder ──────────────────────────────────────────────

    function addWhereRow(field, op, valueType, value) {
        window._tblWhereRows.push({ field: field || '', op: op || '=', valueType: valueType || 'param', value: value || '' });
        renderWhereRows();
    }

    function removeWhereRow(idx) { window._tblWhereRows.splice(idx, 1); renderWhereRows(); }

    function updateWhereRow(idx, key, val) {
        var row = window._tblWhereRows[idx];
        if (!row) return;
        row[key] = val;
        if (key === 'op') {
            if (val === 'IS NULL' || val === 'IS NOT NULL') row.valueType = 'none';
            else if (row.valueType === 'none') row.valueType = 'param';
        }
        if (key === 'field' && val) {
            if (!row.value || row.value.startsWith('{')) {
                row.value = '{' + val.replace(/([A-Z]+)/g, function(m){return m.toLowerCase();}).replace(/[{}]/g,'') + '}';
                row.valueType = 'param';
            }
        }
    }

    function renderWhereRows() {
        var container = document.getElementById('tbl-where-rows');
        if (!container) return;
        var fpFields = (window._tblFieldPicker.allFields || []).map(function(f){return f.FIELDNAME||f.fieldName||'';});
        var html = '';
        window._tblWhereRows.forEach(function(row, i) {
            var isFirst = i === 0;
            var noValue = row.op === 'IS NULL' || row.op === 'IS NOT NULL';
            html += '<div style="display:flex;gap:4px;align-items:center;margin-bottom:6px;flex-wrap:wrap;">';
            if (!isFirst) {
                html += '<select data-wi="' + i + '" data-wk="conn" style="width:60px;font-size:12px;padding:2px 4px;flex-shrink:0;font-weight:bold;color:#1565C0;">' +
                    '<option value="AND" ' + (row.conn!=='OR'?'selected':'') + '>AND</option>' +
                    '<option value="OR" ' + (row.conn==='OR'?'selected':'') + '>OR</option></select>';
            } else { html += '<span style="width:60px;font-size:11px;color:#999;text-align:center;flex-shrink:0;">WHERE</span>'; }
            // Field select
            html += '<select data-wi="' + i + '" data-wk="field" style="width:130px;font-size:12px;padding:2px 4px;"><option value="">--字段--</option>';
            fpFields.forEach(function(fn){html += '<option value="' + esc(fn) + '" ' + (row.field===fn?'selected':'') + '>' + esc(fn) + '</option>';});
            html += '</select>';
            // Op select
            html += '<select data-wi="' + i + '" data-wk="op" style="width:90px;font-size:12px;padding:2px 4px;">' +
                '<option value="=" '+(row.op==='='?'selected':'')+'>=</option>' +
                '<option value="<>" '+(row.op==='<>'?'selected':'')+'><></option>' +
                '<option value=">" '+(row.op==='>'?'selected':'')+'>></option>' +
                '<option value=">=" '+(row.op==='>='?'selected':'')+'>>=</option>' +
                '<option value="<" '+(row.op==='<'?'selected':'')+'><</option>' +
                '<option value="<=" '+(row.op==='<='?'selected':'')+'><=</option>' +
                '<option value="LIKE" '+(row.op==='LIKE'?'selected':'')+'>LIKE</option>' +
                '<option value="IS NULL" '+(row.op==='IS NULL'?'selected':'')+'>IS NULL</option>' +
                '<option value="IS NOT NULL" '+(row.op==='IS NOT NULL'?'selected':'')+'>IS NOT NULL</option></select>';
            // Value type
            html += '<select data-wi="' + i + '" data-wk="valueType" style="width:72px;font-size:12px;padding:2px 4px;'+(noValue?'visibility:hidden;':'')+'">' +
                '<option value="param" '+(row.valueType==='param'?'selected':'')+'>参数</option>' +
                '<option value="fixed" '+(row.valueType==='fixed'?'selected':'')+'>固定值</option></select>';
            // Value input
            if (noValue) {
                html += '<span style="font-size:12px;color:#999;flex:1;">(无值)</span>';
            } else {
                var ph = row.valueType==='fixed'?'如6000':'如{date_from}';
                html += '<input type="text" data-wi="' + i + '" data-wk="value" value="' + esc(row.value||'') + '" placeholder="' + ph + '" style="flex:1;min-width:120px;font-size:12px;padding:2px 6px;">';
            }
            html += '<button class="btn-mini btn-danger" onclick="removeWhereRow(' + i + ')" style="padding:1px 6px;font-size:11px;flex-shrink:0;">删</button></div>';
        });
        container.innerHTML = html || '<div style="font-size:12px;color:#999;padding:4px;">暂无条件，点击上方"添加条件"开始</div>';
        container.querySelectorAll('[data-wi]').forEach(function(el) {
            var idx = parseInt(el.dataset.wi), key = el.dataset.wk;
            if (el.tagName === 'INPUT') el.addEventListener('input', function(){updateWhereRow(idx, key, el.value);});
            else el.addEventListener('change', function(){updateWhereRow(idx, key, el.value);});
        });
    }

    function buildWhereTemplate() {
        var rows = window._tblWhereRows.filter(function(r){return r.field && r.op;});
        var parts = [];
        rows.forEach(function(row, i) {
            var cond = (i > 0 ? (row.conn||'AND') + ' ' : '') + row.field + ' ' + row.op + ' ';
            if (row.op !== 'IS NULL' && row.op !== 'IS NOT NULL') {
                cond += row.valueType === 'fixed' ? "'" + row.value.replace(/'/g, "''") + "'" : "'" + row.value + "'";
            }
            parts.push(cond);
        });
        return parts.join(' ');
    }

    function buildWherePreview() {
        var template = buildWhereTemplate();
        document.getElementById('tbl-where').value = template;
        var preview = document.getElementById('tbl-where-preview');
        if (preview) {
            preview.style.display = template ? '' : 'none';
            preview.textContent = template || '(空)';
        }
        if (template) toast('tbl-msg', 'WHERE已生成', false);
    }

    function parseWhereTemplate(template) {
        if (!template) { window._tblWhereRows = []; renderWhereRows(); return; }
        var rows = [];
        var re = /(AND|OR)?\s*([A-Z_][A-Z0-9_]*)\s*(=|<>|>|<|>=|<=|LIKE|IS NULL|IS NOT NULL)\s*(?:'([^']*)')?/gi;
        var m;
        while ((m = re.exec(template)) !== null) {
            var op = (m[3]||'').replace(/\s+/g, ' ').toUpperCase();
            var rawVal = m[4]||'';
            rows.push({ conn: m[1] ? m[1].toUpperCase() : 'AND', field: m[2]||'', op: op,
                valueType: !rawVal ? 'none' : (rawVal.startsWith('{') ? 'param' : 'fixed'), value: rawVal });
        }
        if (rows.length === 0 && template.trim()) toast('tbl-msg', '无法解析WHERE模板，将保留原始内容', false);
        window._tblWhereRows = rows;
        renderWhereRows();
        if (rows.length > 0) toast('tbl-msg', '已解析 ' + rows.length + ' 个条件', false);
    }

    // ── Sync Page enhancements ───────────────────────────────────────────────

    function extractWhereParams(whereTemplate) {
        var params = [];
        String(whereTemplate||'').replace(/\{([A-Za-z_][A-Za-z0-9_]*)\}/g, function(_, name) {
            if (params.indexOf(name) < 0) params.push(name);
        });
        return params;
    }

    function renderSyncParamInputs() {
        var box = document.getElementById('sync-param-container');
        if (!box) return;
        var sel = document.getElementById('sync-config-id');
        var cfgId = sel ? sel.value : '';
        var cfg = (window._syncTableConfigs || []).find(function(c){return c.id === cfgId;}) || null;
        var params = cfg ? extractWhereParams(cfg.where_template) : [];
        if (!params.length) { box.style.display = 'none'; box.innerHTML = ''; updateSyncActionState(); return; }
        var h = '<div class="form-row"><label>WHERE参数：</label><div style="display:flex;gap:8px;flex-wrap:wrap;">';
        params.forEach(function(p) {
            h += '<label style="width:auto;font-size:12px;color:#555;">' + esc(p) +
                '<input type="text" data-sync-param="' + esc(p) + '" placeholder="' + esc(p) + '" style="display:block;width:150px;margin-top:3px;"></label>';
        });
        h += '</div></div>';
        box.innerHTML = h;
        box.style.display = '';
        updateSyncActionState();
    }

    function collectSyncParams() {
        var params = {};
        document.querySelectorAll('[data-sync-param]').forEach(function(inp) {
            params[inp.dataset.syncParam] = inp.value.trim();
        });
        return params;
    }

    function updateSyncActionState() {
        var hasConfig = !!(document.getElementById('sync-config-id')||{}).value;
        var hasClient = !!(document.getElementById('sync-client-id')||{}).value;
        var exportBtn = document.getElementById('btn-sync-export');
        if (exportBtn) exportBtn.disabled = !(hasConfig && hasClient);
    }

    function doSyncExportExcel() {
        var configId = document.getElementById('sync-config-id').value;
        var clientId = document.getElementById('sync-client-id').value;
        if (!configId || !clientId) { toast('sync-msg', '请选择表配置和客户端', true); return; }
        var maxRows = parseInt(document.getElementById('sync-max-rows').value) || 0;
        var btn = document.getElementById('btn-sync-export');
        setLoading(btn, true);
        var xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/sync/export', true);
        xhr.responseType = 'blob';
        xhr.setRequestHeader('Content-Type', 'application/json');
        xhr.onload = function() {
            setLoading(btn, false);
            if (xhr.status >= 200 && xhr.status < 300) {
                var cd = xhr.getResponseHeader('Content-Disposition') || '';
                var m = cd.match(/filename\*=UTF-8''([^;]+)/) || cd.match(/filename="?([^";]+)"?/);
                var filename = m ? decodeURIComponent(m[1]) : 'sap_export.xlsx';
                var url = URL.createObjectURL(xhr.response);
                var a = document.createElement('a');
                a.href = url; a.download = filename;
                document.body.appendChild(a); a.click(); a.remove();
                URL.revokeObjectURL(url);
                toast('sync-msg', 'Excel已导出', false);
            } else { toast('sync-msg', '导出失败', true); }
        };
        xhr.onerror = function(){ setLoading(btn, false); toast('sync-msg', '导出失败', true); };
        xhr.send(JSON.stringify({ config_id: configId, client_id: clientId, params: collectSyncParams(), max_rows: maxRows }));
    }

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
            // Load clients and restore field picker / WHERE builder
            loadTblFieldClients();
            parseWhereTemplate(c.where_template || '');
            if (c.fields && c.fields.length > 0) {
                window._tblFieldPicker.selected = {};
                c.fields.forEach(function(f){ window._tblFieldPicker.selected[f.toUpperCase()] = true; });
                syncFieldsToTextarea();
            }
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
        window._tblWhereRows = [];
        if (document.getElementById('tbl-where-rows')) renderWhereRows();
        document.getElementById('tbl-field-picker').style.display = 'none';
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

    // ── 表配置执行同步（预览/上传/导出）───────────────────────────────────────

    function loadTblExecuteConfigs() {
        api('GET', '/api/table-configs').then(function(configs) {
            window._syncTableConfigs = configs;
            var sel = document.getElementById('tbl-execute-config-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">-- 选择表配置 --</option>';
            configs.forEach(function(c) {
                if (c.enabled !== false) {
                    sel.innerHTML += '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.sap_table) + ' → ' + esc(c.target_table) + ')</option>';
                }
            });
        });
    }

    function onTblExecuteConfigChange() {
        var sel = document.getElementById('tbl-execute-config-id');
        var card = document.getElementById('tbl-execute-card');
        var clientId = document.getElementById('tbl-execute-client-id');
        var paramContainer = document.getElementById('tbl-execute-param-container');

        if (!sel.value) {
            card.style.display = 'none';
            return;
        }

        card.style.display = '';
        // Load clients
        api('GET', '/api/clients').then(function(clients) {
            clientId.innerHTML = '<option value="">-- 选择客户端 --</option>';
            clients.forEach(function(c) {
                clientId.innerHTML += '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.ashost) + ')</option>';
            });
        });

        // Render WHERE params
        var cfg = (window._syncTableConfigs || []).find(function(c) { return c.id === sel.value; });
        renderTblExecuteParams(cfg);

        // Reset state
        updateTblExecuteActionState();
        document.getElementById('tbl-result-card').style.display = 'none';
        document.getElementById('tbl-where-card').style.display = 'none';
        window._tblPreviewData = null;
    }

    function renderTblExecuteParams(cfg) {
        var box = document.getElementById('tbl-execute-param-container');
        if (!cfg) { box.style.display = 'none'; box.innerHTML = ''; return; }
        var params = extractWhereParams(cfg.where_template);
        if (!params.length) { box.style.display = 'none'; box.innerHTML = ''; return; }
        var h = '<div class="form-row"><label>WHERE参数：</label><div style="display:flex;gap:8px;flex-wrap:wrap;">';
        params.forEach(function(p) {
            h += '<label style="width:auto;font-size:12px;color:#555;">' + esc(p) +
                '<input type="text" data-tbl-execute-param="' + esc(p) + '" placeholder="' + esc(p) + '" style="display:block;width:150px;margin-top:3px;"></label>';
        });
        h += '</div></div>';
        box.innerHTML = h;
        box.style.display = '';
    }

    function collectTblExecuteParams() {
        var params = {};
        document.querySelectorAll('[data-tbl-execute-param]').forEach(function(inp) {
            params[inp.dataset.tblExecuteParam] = inp.value.trim();
        });
        return params;
    }

    function updateTblExecuteActionState() {
        var hasConfig = !!(document.getElementById('tbl-execute-config-id') || {}).value;
        var hasClient = !!(document.getElementById('tbl-execute-client-id') || {}).value;
        var exportBtn = document.getElementById('btn-tbl-export');
        var uploadBtn = document.getElementById('btn-tbl-upload');
        // 导出按钮：需要选择配置、客户端，且已预览数据
        if (exportBtn) exportBtn.disabled = !(hasConfig && hasClient && window._tblPreviewData);
        // 上传按钮：需要选择配置、客户端，且已预览数据
        if (uploadBtn) uploadBtn.disabled = !(hasConfig && hasClient && window._tblPreviewData);
    }

    function doTblPreview() {
        var configId = document.getElementById('tbl-execute-config-id').value;
        var clientId = document.getElementById('tbl-execute-client-id').value;
        if (!configId || !clientId) {
            toast('tbl-execute-msg', '请选择表配置和客户端', true);
            return;
        }
        var params = collectTblExecuteParams();
        var maxRows = parseInt(document.getElementById('tbl-execute-max-rows').value) || 0;

        var btn = document.getElementById('btn-tbl-preview');
        setLoading(btn, true);
        document.getElementById('btn-tbl-upload').disabled = true;
        document.getElementById('btn-tbl-export').disabled = true;
        document.getElementById('tbl-result-card').style.display = 'none';
        document.getElementById('tbl-where-card').style.display = 'none';
        document.getElementById('tbl-result').innerHTML = '<div class="loading">正在从 SAP 获取数据...</div>';
        document.getElementById('tbl-result-card').style.display = '';

        api('POST', '/api/sync/preview', { config_id: configId, client_id: clientId, params: params, override_max_rows: maxRows })
            .then(function(res) {
                setLoading(btn, false);
                if (res.success) {
                    window._tblPreviewData = { configId: configId, clientId: clientId, params: params, maxRows: maxRows, total: res.total };
                    var count = document.getElementById('tbl-preview-count');
                    if (count) count.textContent = ' (' + res.total + ' 条, ' + res.fields.length + ' 字段)';
                    toast('tbl-execute-msg', '预览完成，共 ' + res.total + ' 条', false);
                    renderTblPreviewResult(res);
                    // 启用上传和导出按钮
                    document.getElementById('btn-tbl-upload').disabled = (res.total === 0);
                    document.getElementById('btn-tbl-export').disabled = (res.total === 0);
                    // Show WHERE preview
                    var wp = document.getElementById('tbl-where-preview');
                    if (wp && res.options_used) {
                        wp.textContent = 'RFC_READ_TABLE: ' + esc(res.sap_table) + ' → ' + esc(res.target_table) + '\n' +
                            'FIELDS: ' + res.fields.join(', ') + '\n' +
                            'OPTIONS:\n' + res.options_used.map(function(o) { return '  ' + o; }).join('\n');
                        document.getElementById('tbl-where-card').style.display = '';
                    }
                } else {
                    window._tblPreviewData = null;
                    toast('tbl-execute-msg', res.message || '预览失败', true);
                    document.getElementById('tbl-result').innerHTML = '<div class="empty">预览失败</div>';
                    updateTblExecuteActionState();
                }
            }).catch(function(e) {
                setLoading(btn, false);
                toast('tbl-execute-msg', e.message || '请求失败', true);
                document.getElementById('tbl-result').innerHTML = '<div class="empty">请求失败</div>';
            });
    }

    function renderTblPreviewResult(res) {
        var div = document.getElementById('tbl-result');
        if (!res.data || res.data.length === 0) { div.innerHTML = '<div class="empty">暂无数据</div>'; return; }
        var fields = res.fields.slice(0, 15);
        var h = '<div class="table-container"><table><thead><tr><th>#</th>';
        var fdesc = s.field_descriptions || {};
        fields.forEach(function(f) { var d = fdesc[f] || ''; h += '<th>' + esc(f) + (d ? ' ' + esc(d) : '') + '</th>'; });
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

    function doTblUpload() {
        if (!window._tblPreviewData) {
            toast('tbl-execute-msg', '请先预览数据', true);
            return;
        }
        var d = window._tblPreviewData;
        if (!confirm('确定上传？约 ' + (window._tblPreviewData.total || 0) + ' 条')) return;

        api('POST', '/api/sync/upload', { config_id: d.configId, client_id: d.clientId, params: d.params, override_max_rows: d.maxRows })
            .then(function(res) {
                if (res.success && res.task_id) {
                    window._uploadTaskId = res.task_id;
                    openProgress();
                } else {
                    toast('tbl-execute-msg', res.message || '启动失败', true);
                }
            }).catch(function(e) {
                toast('tbl-execute-msg', e.message || '请求失败', true);
            });
    }

    function doTblExportExcel() {
        var configId = document.getElementById('tbl-execute-config-id').value;
        var clientId = document.getElementById('tbl-execute-client-id').value;
        if (!configId || !clientId) {
            toast('tbl-execute-msg', '请选择表配置和客户端', true);
            return;
        }
        var params = collectTblExecuteParams();
        var maxRows = parseInt(document.getElementById('tbl-execute-max-rows').value) || 0;

        var btn = document.getElementById('btn-tbl-export');
        setLoading(btn, true);
        toast('tbl-execute-msg', '正在导出...', false);

        var xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/sync/export', true);
        xhr.responseType = 'blob';
        xhr.setRequestHeader('Content-Type', 'application/json');
        xhr.onload = function() {
            setLoading(btn, false);
            if (xhr.status >= 200 && xhr.status < 300) {
                var cd = xhr.getResponseHeader('Content-Disposition') || '';
                var m = cd.match(/filename\*=UTF-8''([^;]+)/) || cd.match(/filename="?([^";]+)"?/);
                var filename = m ? decodeURIComponent(m[1]) : 'sap_export.xlsx';
                var url = URL.createObjectURL(xhr.response);
                var a = document.createElement('a');
                a.href = url; a.download = filename;
                document.body.appendChild(a); a.click(); a.remove();
                URL.revokeObjectURL(url);
                toast('tbl-execute-msg', '导出完成', false);
            } else {
                toast('tbl-execute-msg', '导出失败', true);
            }
        };
        xhr.onerror = function() {
            setLoading(btn, false);
            toast('tbl-execute-msg', '网络错误', true);
        };
        xhr.send(JSON.stringify({ config_id: configId, client_id: clientId, params: params, max_rows: maxRows }));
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
            document.getElementById('client-passwd').placeholder = (c.passwd === '******' ? '密码已保存（空则不修改）' : '');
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

    function testClient(id) {
        var btn = document.querySelector('[data-cli-test="' + id + '"]');
        if (btn) { btn.disabled = true; btn.textContent = '测试中...'; }
        api('POST', '/api/clients/' + id + '/test').then(function(r) {
            if (btn) { btn.disabled = false; btn.textContent = '测试'; }
            toast('client-msg', (r.success ? '成功: ' : '失败: ') + r.message, !r.success);
        }).catch(function(e) {
            if (btn) { btn.disabled = false; btn.textContent = '测试'; }
            toast('client-msg', '失败: ' + (e.message || '请求失败'), true);
        });
    }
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
        function on(elId, event, handler) {
            var el = document.getElementById(elId);
            if (el) { el.addEventListener(event, handler); }
            else { console.warn('Init: element not found:', elId); }
        }

        // Nav
        document.querySelectorAll('.nav-link').forEach(function(n) {
            n.addEventListener('click', function(e) { e.preventDefault(); showPage(this.dataset.page); });
        });

        // Sync
        on('btn-preview', 'click', doPreview);
        on('btn-upload', 'click', doUpload);
        on('btn-sync-export', 'click', doSyncExportExcel);
        on('sync-advanced-toggle', 'click', function() {
            var b = document.getElementById('sync-advanced-body');
            if (b) { b.classList.toggle('open'); this.textContent = b.classList.contains('open') ? '▾ 高级选项' : '▸ 高级选项'; }
        });

        // Table Configs
        on('btn-save-tbl', 'click', saveTableConfig);
        on('btn-cancel-tbl', 'click', cancelTblEdit);
        on('btn-fetch-sap-fields', 'click', fetchSapFields);
        on('btn-fields-select-visible', 'click', selectVisibleFields);
        on('btn-fields-clear', 'click', clearFieldSelection);
        on('btn-where-add', 'click', function() { addWhereRow('', '=', 'param', ''); });
        on('btn-where-build', 'click', buildWherePreview);
        on('btn-where-parse', 'click', function() {
            parseWhereTemplate(document.getElementById('tbl-where').value);
        });

        // Query
        on('query-table', 'change', onQueryTableChange);
        on('btn-query', 'click', doQuery);
        on('btn-query-export', 'click', doExportExcel);
        on('btn-query-clear', 'click', clearQuery);

        // Config
        on('btn-save-sap', 'click', saveSAPConfig);
        on('btn-test-sap', 'click', testSAPConfig);
        on('btn-save-db', 'click', saveDBConfig);
        on('btn-test-db', 'click', testDBConfig);

        // Clients
        on('btn-add-client', 'click', addOrUpdateClient);
        on('btn-cancel-client', 'click', cancelClientEdit);

        // Scheduler
        on('sched-type', 'change', toggleSchedFields);
        on('btn-save-sched', 'click', saveSched);
        on('btn-cancel-sched', 'click', cancelSchedEdit);
        on('btn-once-submit', 'click', submitOnce);
        on('btn-refresh-once', 'click', loadOnceTasks);

        // Progress modal
        on('progress-close-btn', 'click', closeProgress);
        on('progress-cancel-btn', 'click', function() {
            if (!window._uploadTaskId) return;
            if (!confirm('确定取消？')) return;
            api('DELETE', '/api/sync/upload/' + window._uploadTaskId).then(function(r) {
                toast('sync-msg', r.success ? '取消请求已发送' : '取消失败', !r.success);
            });
        });

        // Init
        loadSyncConfigs(); loadSyncClients(); loadConfig();

        // Sync config/client change handlers
        on('sync-config-id', 'change', function() {
            renderSyncParamInputs();
            updateSyncActionState();
        });
        on('sync-client-id', 'change', updateSyncActionState);
    });


    function parseFieldDescriptions(text) {
        var result = {};
        if (!text || !text.trim()) return result;
        var lines = text.split(/\r?\n/);
        for (var i = 0; i < lines.length; i++) {
            var line = lines[i].trim();
            if (!line) continue;
            var eqIdx = line.indexOf("=");
            if (eqIdx > 0) {
                var key = line.substring(0, eqIdx).trim();
                var val = line.substring(eqIdx + 1).trim();
                if (key && val) result[key] = val;
            }
        }
        return result;
    }

    // ═══ RFC Page - Generic RFC Platform ═══

    window._rfcConfigs = [];
    window._rfcConfigMeta = null;
    window._rfcUploadState = null;
    window._rfcUploadTaskId = null;
    window._rfcPollTimer = null;

    window.loadRfcPage = function() {
        loadRfcConfigs();
        loadRfcClientsForSelect('rfc-execute-client-id');
    };

    function loadRfcConfigs() {
        api('GET', '/api/rfc/configs').then(function(configs) {
            window._rfcConfigs = configs || [];
            renderRfcConfigList(window._rfcConfigs);
        }).catch(function(e) { console.error('loadRfcConfigs error:', e); });
    }

    function renderRfcConfigList(configs) {
        var tbody = document.getElementById('rfc-configs-body');
        if (!tbody) return;
        var search = (document.getElementById('rfc-config-search') || {}).value || '';
        var filtered = configs.filter(function(c) {
            return !search || c.name.toLowerCase().indexOf(search.toLowerCase()) >= 0
                || c.rfc_name.toLowerCase().indexOf(search.toLowerCase()) >= 0;
        });
        if (filtered.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" class="empty">无RFC配置' + (search ? '（无匹配）' : '') + '</td></tr>';
            return;
        }
        tbody.innerHTML = filtered.map(function(c) {
            var status = c.enabled === false ? '<span style="color:#999;">禁用</span>' : '<span style="color:green;">启用</span>';
            return '<tr>' +
                '<td>' + esc(c.name) + '</td>' +
                '<td style="font-family:Consolas;font-size:12px;">' + esc(c.rfc_name) + '</td>' +
                '<td>' + esc(c.target_table || '-') + '</td>' +
                '<td>' + esc(c.sync_mode || 'merge') + '</td>' +
                '<td>' + status + '</td>' +
                '<td>' +
                '<button class="btn-mini" data-rfc-edit="' + c.id + '">编辑</button> ' +
                '<button class="btn-mini btn-danger" data-rfc-del="' + c.id + '">删除</button>' +
                '</td></tr>';
        }).join('');
        tbody.querySelectorAll('[data-rfc-edit]').forEach(function(b) {
            b.onclick = function() { openRfcConfigModal(b.dataset.rfcEdit); };
        });
        tbody.querySelectorAll('[data-rfc-del]').forEach(function(b) {
            b.onclick = function() { delRfcConfig(b.dataset.rfcDel); };
        });
        var execSelect = document.getElementById('rfc-execute-config-id');
        if (execSelect) {
            execSelect.innerHTML = '<option value="">-- 选择配置 --</option>' +
                configs.map(function(c) {
                    return '<option value="' + c.id + '">' + esc(c.name) + ' (' + esc(c.rfc_name) + ')</option>';
                }).join('');
        }
    }

    function loadRfcClientsForSelect(selectId) {
        var sel = document.getElementById(selectId);
        if (!sel) return;
        api('GET', '/api/clients').then(function(clients) {
            sel.innerHTML = '<option value="">-- 选择客户端 --</option>' +
                (clients || []).map(function(c) {
                    return '<option value="' + c.id + '">' + esc(c.name) + '</option>';
                }).join('');
        }).catch(function() {});
    }

    function loadRfcClientsForConfigModal() {
        return api('GET', '/api/clients').then(function(clients) {
            var sel = document.getElementById('rfc-config-client-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">-- 选择客户端 --</option>' +
                (clients || []).map(function(c) {
                    return '<option value="' + c.id + '">' + esc(c.name) + '</option>';
                }).join('');
            return clients || [];
        }).catch(function() { return []; });
    }

    // 诊断函数：暴露到 window 供浏览器控制台调试
    window._debugRfcConfig = function() {
        var importDiv = document.getElementById('rfc-config-import-params');
        var tablesDiv = document.getElementById('rfc-config-tables-params');
        var allBtns = tablesDiv ? tablesDiv.querySelectorAll('button') : [];
        var addTrBtns = document.querySelectorAll('[data-add-tr]');
        var allInputs = document.querySelectorAll('#rfc-config-tables-params input');
        var editingInfo = window._rfcEditingConfig ?
            'name=' + window._rfcEditingConfig.name + ' id=' + window._rfcEditingConfig.id : 'null';
        var metaInfo = window._rfcConfigMeta ?
            'EXISTS: import=' + ((window._rfcConfigMeta.import||[]).length) + ' tables=' + ((window._rfcConfigMeta.tables||[]).length) : 'null';
        if (window._rfcConfigMeta && window._rfcConfigMeta.tables) {
            metaInfo += ' [' + window._rfcConfigMeta.tables.map(function(t){return t.name;}).join(',') + ']';
        }
        var msg = [
            '=== RFC Config 诊断 ===',
            '_rfcEditingConfig: ' + editingInfo,
            '_rfcConfigMeta: ' + metaInfo,
            'modal: ' + (document.getElementById('rfc-config-modal')||{}).style.display,
            'import-params children: ' + (importDiv ? importDiv.children.length : -1),
            'tables-params children: ' + (tablesDiv ? tablesDiv.children.length : -1),
            'tables-params buttons: ' + allBtns.length,
            '[data-add-tr] count: ' + addTrBtns.length,
            'tables-params inputs: ' + allInputs.length,
            'client-id: ' + (document.getElementById('rfc-config-client-id')||{}).value,
            'rfc-name: ' + (document.getElementById('rfc-config-funcname')||{}).value,
            'configs cache: ' + ((window._rfcConfigs && window._rfcConfigs.length) || '0'),
            '(不触发 autoDiscover，只读状态)',
        ].join('\n');
        alert(msg);
        console.log('[DEBUG]', msg);
    };

    function openRfcConfigModal(id) {
        var modal = document.getElementById('rfc-config-modal');
        document.getElementById('rfc-config-modal-title').textContent = id ? '编辑 RFC 配置' : '新建 RFC 配置';
        document.getElementById('rfc-config-edit-id').value = id || '';
        document.getElementById('rfc-config-name').value = '';
        document.getElementById('rfc-config-funcname').value = '';
        document.getElementById('rfc-config-target').value = '';
        document.getElementById('rfc-config-sync-mode').value = 'merge';
        document.getElementById('rfc-config-keys').value = '';
        document.getElementById('rfc-config-desc').value = '';
        document.getElementById('rfc-config-field-desc').value = '';
        document.getElementById('rfc-config-import-params').innerHTML = '';
        document.getElementById('rfc-config-tables-params').innerHTML = '';
        document.getElementById('rfc-config-msg').textContent = '';
        document.getElementById('rfc-config-msg').style.display = 'none';
        window._rfcConfigMeta = null;
        window._rfcEditingConfig = null;
        modal.style.display = 'flex';  // show modal immediately

        if (id) {
            // Chain: load clients FIRST, then fetch config and auto-discover
            loadRfcClientsForConfigModal().then(function() {
                // Now clients are populated in dropdown, safe to set value
                return api('GET', '/api/rfc/configs');
            }).then(function(configs) {
                console.log('[RFC] openRfcConfigModal: loaded ' + configs.length + ' configs');
                window._rfcConfigs = configs; // refresh cache
                var c = null;
                for (var i = 0; i < configs.length; i++) {
                    if (configs[i].id === id) { c = configs[i]; break; }
                }
                if (!c) {
                    console.error('[RFC] openRfcConfigModal: config not found for id=' + id);
                    return;
                }
                console.log('[RFC] openRfcConfigModal: found config, name=' + c.name);
                // Fill in all form fields
                document.getElementById('rfc-config-name').value = c.name || '';
                document.getElementById('rfc-config-funcname').value = c.rfc_name || '';
                document.getElementById('rfc-config-target').value = c.target_table || '';
                document.getElementById('rfc-config-sync-mode').value = c.sync_mode || 'merge';
                document.getElementById('rfc-config-keys').value = (c.key_fields || []).join('\n');
                document.getElementById('rfc-config-desc').value = c.description || '';
                var fdesc = c.field_descriptions || {};
                var fdescLines = Object.keys(fdesc).map(function(k) { return k + '=' + fdesc[k]; });
                document.getElementById('rfc-config-field-desc').value = fdescLines.join('\n');
                document.getElementById('rfc-config-client-id').value = c.client_id || '';
                document.getElementById('rfc-config-import-params').innerHTML = '<div style="color:#999;font-size:12px;padding:8px;">正在发现接口...</div>';
                document.getElementById('rfc-config-tables-params').innerHTML = '';
                window._rfcEditingConfig = c;
                console.log('[RFC] _rfcEditingConfig SET: name=' + c.name + ', hasTables=' + ((c.tables_params || {}).keys ? 'yes' : 'no'));
                // Clients now definitely available in dropdown — safe to discover
                autoDiscoverForEdit();
            }).catch(function(e) {
                console.error('[RFC] openRfcConfigModal: failed', e);
            });
        } else {
            loadRfcClientsForConfigModal();
        }
    }

    
    function showDiscoveryError(errMsg) {
        var importDiv = document.getElementById("rfc-config-import-params");
        importDiv.innerHTML = '<div style="background:#FFF3E0;border:1px solid #FF9800;padding:10px;border-radius:4px;margin-bottom:8px;"><b style="color:#E65100;">接口发现失败</b><br><span style="font-size:12px;color:#666;">' + esc(errMsg || "未知错误") + '</span><br><span style="font-size:11px;color:#999;">原因: SAP 可能未开放 RFC_GET_FUNCTION_INTERFACE 权限，或函数名不存在</span></div>';
        renderSavedRfcParamsFallback(window._rfcEditingConfig);
    }
    function renderSavedRfcParamsFallback(config) {
        // Used when SAP interface discovery is unavailable while editing.
        // It preserves existing saved values so the user can still see and edit them.
        config = config || {};
        var importParams = config.import_params || {};
        var importDiv = document.getElementById('rfc-config-import-params');
        var importHtml = '<div style="font-weight:bold;margin-bottom:6px;">导入参数</div>';
        var importKeys = Object.keys(importParams);
        if (!importKeys.length) {
            importHtml += '<div style="color:#999;font-size:12px;">无已保存导入参数</div>';
        } else {
            importKeys.forEach(function(k) {
                importHtml += '<div style="margin-bottom:4px;">' +
                    '<label style="display:inline-block;width:120px;font-size:12px;">' + esc(k) + '</label>' +
                    '<input type="text" data-param="' + esc(k) + '" value="' + esc(importParams[k]) + '" ' +
                    'style="width:180px;font-size:12px;padding:2px 6px;">' +
                    '</div>';
            });
        }
        importDiv.innerHTML = '<div style=font-size:11px;color:#1976D2;margin-bottom:6px;">发现: 导入参数 ' + (meta.import || []).length + '  个, 表格参数 ' + (meta.tables || []).length + '  个</div>' + importHtml;

        var tablesParams = config.tables_params || {};
        var tablesDiv = document.getElementById('rfc-config-tables-params');
        tablesDiv.innerHTML = '';
        var titleDiv = document.createElement('div');
        titleDiv.style.cssText = 'font-weight:bold;margin-bottom:6px;';
        titleDiv.textContent = '表格参数';
        tablesDiv.appendChild(titleDiv);

        appendManualRfcTableParamButton(tablesDiv);
        Object.keys(tablesParams).forEach(function(tn) {
            var rows = Array.isArray(tablesParams[tn]) ? tablesParams[tn] : [];
            var fieldNames = [];
            rows.forEach(function(row) {
                Object.keys(row || {}).forEach(function(f) {
                    if (fieldNames.indexOf(f) < 0) fieldNames.push(f);
                });
            });

            tablesDiv.appendChild(createRfcTableParamBlock(tn, fieldNames, rows));
        });
    }

    function autoDiscoverForEdit() {
        // Automatically discover RFC interface when editing, then restore saved values
        var clientId = document.getElementById('rfc-config-client-id').value;
        var rfcName = document.getElementById('rfc-config-funcname').value.trim().toUpperCase();
        console.log('[RFC] autoDiscoverForEdit: clientId=' + clientId + ', rfcName=' + rfcName);
        if (!clientId || !rfcName) {
            document.getElementById('rfc-config-import-params').innerHTML = '<div style="color:#999;font-size:12px;">缺少客户端或RFC函数名，请手动点击"发现接口"</div>';
            console.log('[RFC] autoDiscoverForEdit: missing clientId or rfcName, returning');
            return;
        }
        api('POST', '/api/rfc/discover', { rfc_name: rfcName, client_id: clientId }).then(function(res) {
            console.log('[RFC] autoDiscoverForEdit: API response success=' + res.success + ', tables=' + ((res.tables && res.tables.length) || 0) + ', _rfcEditingConfig=' + (window._rfcEditingConfig ? window._rfcEditingConfig.name : 'null'));
            if (res.success) {
                window._rfcConfigMeta = res;
                renderRfcConfigParams(res);
                // Restore saved import param values
                var savedImport = (window._rfcEditingConfig || {}).import_params || {};
                document.querySelectorAll('#rfc-config-import-params input[data-param]').forEach(function(inp) {
                    if (savedImport.hasOwnProperty(inp.dataset.param)) {
                        inp.value = savedImport[inp.dataset.param] || '';
                    }
                });
                // Restore saved table param rows
                var savedTables = (window._rfcEditingConfig || {}).tables_params || {};
                restoreTableParamRows(savedTables);
                if (!document.getElementById('rfc-config-target').value) {
                    document.getElementById('rfc-config-target').value = 'SAP_' + rfcName;
                }
            } else {
                document.getElementById('rfc-config-import-params').innerHTML = '<div style="color:#f44336;font-size:12px;">接口发现失败: ' + esc(res.error || res.message || '') + ' — 请手动点击"发现接口"重试</div>';
                showDiscoveryError(res.error || res.message || '');
            }
        }).catch(function(e) {
            document.getElementById('rfc-config-import-params').innerHTML = '<div style="color:#f44336;font-size:12px;">接口发现失败: ' + esc(e.message || '请求失败') + ' — 请手动点击"发现接口"重试</div>';
            showDiscoveryError(e.message || '');
        });
    }

    function appendRfcTableParamRow(container, tableName, fields, values) {
        console.log('[RFC] appendRfcTableParamRow called. tableName=' + tableName + ', fields.length=' + (fields ? fields.length : 0));
        var rowDiv = document.createElement('div');
        rowDiv.className = 'rfc-table-param-row';
        rowDiv.style.marginBottom = '4px';
        var removeBtn = document.createElement('button');
        removeBtn.className = 'btn-mini btn-danger';
        removeBtn.style.cssText = 'padding:1px 4px;font-size:10px;margin-right:4px;';
        removeBtn.textContent = '删';
        removeBtn.onclick = function() { rowDiv.remove(); };
        rowDiv.appendChild(removeBtn);
        rowDiv.appendChild(document.createTextNode(' '));
        var fieldList = fields || [];
        if (fieldList.length === 0 && values) {
            fieldList = Object.keys(values);
        }
        fieldList.forEach(function(fieldName) {
            var inp = document.createElement('input');
            inp.type = 'text';
            inp.dataset.table = tableName;
            inp.dataset.field = fieldName;
            inp.placeholder = fieldName;
            inp.value = values && values[fieldName] !== undefined ? values[fieldName] : '';
            inp.style.cssText = 'width:100px;font-size:11px;margin-right:2px;padding:1px 4px;';
            rowDiv.appendChild(inp);
        });
        if (fieldList.length === 0) {
            addDynamicRfcFieldPair(rowDiv, '', '');
        }
        var addFieldBtn = document.createElement('button');
        addFieldBtn.type = 'button';
        addFieldBtn.className = 'btn-mini';
        addFieldBtn.style.cssText = 'padding:1px 6px;font-size:10px;margin-left:2px;background:#6c757d;';
        addFieldBtn.textContent = '+ 字段';
        addFieldBtn.onclick = function() { addDynamicRfcFieldPair(rowDiv, '', ''); };
        rowDiv.appendChild(addFieldBtn);
        container.appendChild(rowDiv);
    }

    function addDynamicRfcFieldPair(rowDiv, fieldName, value) {
        var pair = document.createElement('span');
        pair.style.cssText = 'display:inline-flex;align-items:center;gap:2px;margin-right:4px;margin-bottom:3px;';
        var nameInp = document.createElement('input');
        nameInp.type = 'text';
        nameInp.className = 'rfc-dyn-field-name';
        nameInp.placeholder = '字段名';
        nameInp.value = fieldName || '';
        nameInp.style.cssText = 'width:90px;font-size:11px;padding:1px 4px;';
        var valInp = document.createElement('input');
        valInp.type = 'text';
        valInp.className = 'rfc-dyn-field-value';
        valInp.placeholder = '值';
        valInp.value = value || '';
        valInp.style.cssText = 'width:110px;font-size:11px;padding:1px 4px;';
        var del = document.createElement('button');
        del.type = 'button';
        del.className = 'btn-mini btn-danger';
        del.style.cssText = 'padding:1px 4px;font-size:10px;';
        del.textContent = 'x';
        del.onclick = function() { pair.remove(); };
        pair.appendChild(nameInp);
        pair.appendChild(valInp);
        pair.appendChild(del);
        rowDiv.appendChild(pair);
    }

    function getRfcTableFieldNamesFromBlock(block) {
        var fieldInput = block.querySelector('[data-rfc-table-fields]');
        var raw = fieldInput ? fieldInput.value : '';
        return raw.split(/[\n,]/).map(function(s) { return s.trim(); }).filter(function(s, idx, arr) {
            return s && arr.indexOf(s) === idx;
        });
    }

    function createRfcTableParamBlock(tableName, fields, rows) {
        var outerDiv = document.createElement('div');
        outerDiv.style.cssText = 'margin-bottom:8px;border:1px solid #ddd;padding:6px;border-radius:4px;';
        outerDiv.dataset.rfcTableParam = '1';
        outerDiv.dataset.rtp = tableName || '';

        var headerDiv = document.createElement('div');
        headerDiv.style.cssText = 'display:flex;align-items:center;gap:6px;margin-bottom:6px;';
        var nameLabel = document.createElement('span');
        nameLabel.style.cssText = 'font-weight:bold;font-size:12px;';
        nameLabel.textContent = '表名';
        headerDiv.appendChild(nameLabel);

        var nameInput = document.createElement('input');
        nameInput.type = 'text';
        nameInput.dataset.rfcTableName = '1';
        nameInput.value = tableName || '';
        nameInput.placeholder = 'TABLE 参数名';
        nameInput.style.cssText = 'width:170px;font-size:12px;padding:2px 6px;font-family:Consolas;';
        headerDiv.appendChild(nameInput);

        var fieldsLabel = document.createElement('span');
        fieldsLabel.style.cssText = 'font-weight:bold;font-size:12px;margin-left:4px;';
        fieldsLabel.textContent = '字段';
        headerDiv.appendChild(fieldsLabel);

        var fieldsInput = document.createElement('input');
        fieldsInput.type = 'text';
        fieldsInput.dataset.rfcTableFields = '1';
        fieldsInput.value = (fields || []).join(',');
        fieldsInput.placeholder = '字段名，逗号分隔；留空则每行手动填字段名';
        fieldsInput.style.cssText = 'flex:1;min-width:180px;font-size:12px;padding:2px 6px;font-family:Consolas;';
        headerDiv.appendChild(fieldsInput);

        var removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn-mini btn-danger';
        removeBtn.textContent = '删除';
        removeBtn.onclick = function() { outerDiv.remove(); };
        headerDiv.appendChild(removeBtn);
        outerDiv.appendChild(headerDiv);

        var container = document.createElement('div');
        container.id = 'rfc-tr-' + (tableName || ('manual-' + Date.now()));
        container.dataset.rfcRows = '1';
        outerDiv.appendChild(container);

        var rowList = Array.isArray(rows) ? rows : [];
        if (rowList.length > 0) {
            rowList.forEach(function(rowData) {
                appendRfcTableParamRow(container, tableName, fields || [], rowData);
            });
        } else {
            appendRfcTableParamRow(container, tableName, fields || [], {});
        }

        var addBtn = document.createElement('button');
        addBtn.type = 'button';
        addBtn.className = 'btn-mini';
        addBtn.style.marginTop = '4px';
        addBtn.textContent = '+ 添加行';
        addBtn.onclick = function() {
            appendRfcTableParamRow(container, nameInput.value.trim(), getRfcTableFieldNamesFromBlock(outerDiv), {});
        };
        outerDiv.appendChild(addBtn);
        return outerDiv;
    }

    function appendManualRfcTableParamButton(tablesDiv) {
        var bar = document.createElement('div');
        bar.style.cssText = 'margin-bottom:8px;';
        var addTableBtn = document.createElement('button');
        addTableBtn.type = 'button';
        addTableBtn.className = 'btn-mini';
        addTableBtn.textContent = '+ 手动添加表格参数';
        addTableBtn.onclick = function() {
            var tableName = window.prompt('请输入 TABLE 参数名，例如 SHOWLIST 或 IT_DATA：', '');
            if (tableName === null) return;
            tableName = tableName.trim();
            if (!tableName) {
                toast('rfc-config-msg', '请输入 TABLE 参数名', true);
                return;
            }
            var fieldsRaw = window.prompt('请输入字段名，多个字段用逗号分隔；不确定可留空，稍后逐行填写字段名：', '');
            var fields = (fieldsRaw || '').split(/[\n,]/).map(function(s) { return s.trim(); }).filter(Boolean);
            tablesDiv.appendChild(createRfcTableParamBlock(tableName, fields, []));
        };
        bar.appendChild(addTableBtn);
        tablesDiv.appendChild(bar);
    }

    function restoreTableParamRows(savedTables) {
        // Reconstruct table parameter rows from saved config data
        // Uses DOM API (container IDs are now set directly from t.name)
        savedTables = savedTables || {};
        var metaTables = (window._rfcConfigMeta && window._rfcConfigMeta.tables) || [];
        console.log('[RFC] restoreTableParamRows: metaTables=' + metaTables.length + ', savedTables=' + JSON.stringify(savedTables));
        metaTables.forEach(function(metaT) {
            var tn = metaT.name;
            var block = document.querySelector('[data-rfc-table-param][data-rtp="' + tn.replace(/"/g, '\\"') + '"]');
            var container = block ? block.querySelector('[data-rfc-rows]') : document.getElementById('rfc-tr-' + tn);
            if (!container) return;
            container.innerHTML = '';
            var fieldNames = (metaT.fields || []).map(function(f) { return f.name; });
            var rows = Array.isArray(savedTables[tn]) ? savedTables[tn] : [];
            if (rows.length === 0) rows = [{}];
            rows.forEach(function(rowData) {
                appendRfcTableParamRow(container, tn, fieldNames, rowData);
            });
        });
    }

    function closeRfcConfigModal() {
        try {
            var modal = document.getElementById('rfc-config-modal');
            if (modal) modal.style.display = 'none';
        } catch(e) {
            alert('关闭出错: ' + (e.message || e));
        }
    }

    var _discoverRfcBusy = false;
    function discoverRfcForConfig() {
        if (_discoverRfcBusy) return;
        var clientId = document.getElementById('rfc-config-client-id').value;
        var rfcName = document.getElementById('rfc-config-funcname').value.trim().toUpperCase();
        if (!clientId) { toast('rfc-config-msg', '请选择客户端', true); return; }
        if (!rfcName) { toast('rfc-config-msg', '请填写RFC函数名', true); return; }
        var btn = document.getElementById('btn-rfc-discover');
        _discoverRfcBusy = true;
        setLoading(btn, true);
        api('POST', '/api/rfc/discover', { rfc_name: rfcName, client_id: clientId }).then(function(res) {
            _discoverRfcBusy = false;
            setLoading(btn, false);
            console.log('[RFC] discoverRfcForConfig: success=' + res.success + ', tables=' + ((res.tables && res.tables.length) || 0));
            if (res.success) {
                window._rfcConfigMeta = res;
                renderRfcConfigParams(res);
                // Restore saved import param values when editing
                var savedImport = (window._rfcEditingConfig || {}).import_params || {};
                document.querySelectorAll('#rfc-config-import-params input[data-param]').forEach(function(inp) {
                    if (savedImport.hasOwnProperty(inp.dataset.param)) {
                        inp.value = savedImport[inp.dataset.param] || '';
                    }
                });
                // Restore saved table param rows when editing
                var savedTables = (window._rfcEditingConfig || {}).tables_params || {};
                restoreTableParamRows(savedTables);
                if (!document.getElementById('rfc-config-target').value) {
                    document.getElementById('rfc-config-target').value = 'SAP_' + rfcName;
                }
                toast('rfc-config-msg', '接口发现成功', false);
            } else {
                toast('rfc-config-msg', res.error || res.message || '接口发现失败', true);
                showDiscoveryError(res.error || res.message || '');
            }
        }).catch(function(e) {
            _discoverRfcBusy = false;
            setLoading(btn, false);
            toast('rfc-config-msg', e.message || '请求失败', true);
            showDiscoveryError(e.message || '');
        });
    }

    function renderRfcConfigParams(meta) {
        var importDiv = document.getElementById('rfc-config-import-params');
        var importHtml = '<div style="font-weight:bold;margin-bottom:6px;">导入参数</div>';
        (meta.import || []).forEach(function(p) {
            importHtml += '<div style="margin-bottom:4px;">' +
                '<label style="display:inline-block;width:120px;font-size:12px;">' + esc(p.name) + '</label>' +
                '<input type="text" data-param="' + esc(p.name) + '" value="' + esc(p.default || '') + '" ' +
                'placeholder="' + esc(p.type) + '" style="width:180px;font-size:12px;padding:2px 6px;">' +
                '</div>';
        });
        if (!meta.import || meta.import.length === 0) {
            importHtml += '<div style="color:#999;font-size:12px;">无导入参数</div>';
        }
        importDiv.innerHTML = '<div style=font-size:11px;color:#E65100;margin-bottom:6px;">离线: 接口发现未成功，显示已保存的配置参数</div>' + importHtml;

        // Build table params using DOM API to avoid any innerHTML encoding issues
        var tablesDiv = document.getElementById('rfc-config-tables-params');
        tablesDiv.innerHTML = '';  // clear
        var titleDiv = document.createElement('div');
        titleDiv.style.cssText = 'font-weight:bold;margin-bottom:6px;';
        titleDiv.textContent = '表格参数';
        tablesDiv.appendChild(titleDiv);

        var metaTables = meta.tables || [];
        console.log('[RFC] renderRfcConfigParams: meta.tables count=' + metaTables.length);
        if (metaTables.length === 0) {
            var emptyDiv = document.createElement('div');
            emptyDiv.style.cssText = 'color:#999;font-size:12px;';
            emptyDiv.textContent = '接口未返回表格参数；如需传 TABLE 参数，可手动添加。';
            tablesDiv.appendChild(emptyDiv);
            appendManualRfcTableParamButton(tablesDiv);
            return;
        }
        appendManualRfcTableParamButton(tablesDiv);

        metaTables.forEach(function(t, i) {
            console.log('[RFC] renderRfcConfigParams: building table #' + i + ' name=' + t.name + ' keys=' + Object.keys(t).join(','));
            var fieldNames = (t.fields || []).map(function(f) { return f.name; });
            tablesDiv.appendChild(createRfcTableParamBlock(t.name, fieldNames, []));
            console.log('[RFC] renderRfcConfigParams: done building table #' + i);
        });
    }

    function onRfcConfigSelect() {
        var configId = document.getElementById('rfc-execute-config-id').value;
        if (!configId) {
            document.getElementById('rfc-execute-card').style.display = 'none';
            return;
        }
        document.getElementById('rfc-execute-card').style.display = '';
        var c = window._rfcConfigs.find(function(x) { return x.id === configId; });
        if (!c) return;
        document.getElementById('rfc-execute-client-id').value = c.client_id || '';
        var div = document.getElementById('rfc-execute-params');
        div.innerHTML = '';
        var imp = c.import_params || {};
        Object.keys(imp).forEach(function(k) {
            div.innerHTML += '<div style="margin-bottom:6px;">' +
                '<label style="display:inline-block;width:120px;font-size:12px;">' + esc(k) + '</label>' +
                '<input type="text" data-param="' + esc(k) + '" value="' + esc(imp[k]) + '" ' +
                'style="width:200px;font-size:12px;padding:3px 6px;">' +
                '</div>';
        });
    }

    function collectRfcConfigFormData() {
        var importParams = {};
        document.querySelectorAll('#rfc-config-import-params input[data-param]').forEach(function(inp) {
            if (inp.value.trim()) importParams[inp.dataset.param] = inp.value.trim();
        });
        var tablesParams = {};
        document.querySelectorAll('#rfc-config-tables-params [data-rfc-table-param]').forEach(function(block) {
            var nameInput = block.querySelector('[data-rfc-table-name]');
            var tableName = nameInput ? nameInput.value.trim() : '';
            if (!tableName) return;
            var container = block.querySelector('[data-rfc-rows]');
            if (!container) return;
            var rows = [];
            container.querySelectorAll('.rfc-table-param-row').forEach(function(div) {
                var row = {};
                var inputs = div.querySelectorAll('input[data-field]');
                var hasData = false;
                inputs.forEach(function(inp) {
                    if (inp.value.trim()) hasData = true;
                    row[inp.dataset.field] = inp.value.trim();
                });
                div.querySelectorAll('span').forEach(function(pair) {
                    var nameInp = pair.querySelector('.rfc-dyn-field-name');
                    var valInp = pair.querySelector('.rfc-dyn-field-value');
                    if (!nameInp || !valInp) return;
                    var fieldName = nameInp.value.trim();
                    if (!fieldName) return;
                    row[fieldName] = valInp.value.trim();
                    hasData = true;
                });
                if (hasData) rows.push(row);
            });
            if (rows.length > 0) tablesParams[tableName] = rows;
        });
        var keyFields = (document.getElementById('rfc-config-keys').value || '')
            .split(/[\n,]/)
            .map(function(s) { return s.trim(); })
            .filter(function(s) { return s; });
        return {
            name: document.getElementById('rfc-config-name').value.trim() || 'Untitled',
            rfc_name: document.getElementById('rfc-config-funcname').value.trim().toUpperCase() || '',
            client_id: document.getElementById('rfc-config-client-id').value,
            target_table: document.getElementById('rfc-config-target').value.trim() || '',
            sync_mode: document.getElementById('rfc-config-sync-mode').value,
            key_fields: keyFields,
            description: document.getElementById('rfc-config-desc').value.trim() || '',
            import_params: importParams,
            field_descriptions: parseFieldDescriptions(document.getElementById('rfc-config-field-desc').value),
            tables_params: tablesParams
        };
    }

    var _saveRfcBusy = false;
    function saveRfcConfig() {
        if (_saveRfcBusy) return;
        try {
            _saveRfcBusy = true;
            var data = collectRfcConfigFormData();
            if (!data.name) { toast('rfc-config-msg', '请填写配置名称', true); _saveRfcBusy = false; return; }
            if (!data.rfc_name) { toast('rfc-config-msg', '请填写RFC函数名', true); _saveRfcBusy = false; return; }
            if (!data.client_id) { toast('rfc-config-msg', '请选择客户端', true); _saveRfcBusy = false; return; }
            if (!data.target_table) { toast('rfc-config-msg', '请填写目标表名', true); _saveRfcBusy = false; return; }
            var id = document.getElementById('rfc-config-edit-id').value;
            var url = id ? '/api/rfc/configs/' + id : '/api/rfc/configs';
            var method = id ? 'PUT' : 'POST';
            api(method, url, data).then(function(res) {
                _saveRfcBusy = false;
                if (res.success) {
                    toast('rfc-config-msg', '保存成功', false);
                    document.getElementById('rfc-config-modal').style.display = 'none';
                    loadRfcConfigs();
                } else {
                    toast('rfc-config-msg', res.message || '保存失败', true);
                }
            }).catch(function(e) { _saveRfcBusy = false; toast('rfc-config-msg', e.message || '请求失败', true); });
        } catch(e) {
            _saveRfcBusy = false;
            alert('保存出错: ' + (e.message || e));
        }
    }

    function delRfcConfig(id) {
        if (!confirm('确定删除该RFC配置？')) return;
        api('DELETE', '/api/rfc/configs/' + id).then(function(res) {
            loadRfcConfigs();
        }).catch(function(e) { alert('删除失败: ' + (e.message || e.detail || e)); });
    }

    function executeRfcConfig() {
        var configId = document.getElementById('rfc-execute-config-id').value;
        var clientId = document.getElementById('rfc-execute-client-id').value;
        if (!configId) { toast('rfc-execute-msg', '请选择配置', true); return; }
        var config = window._rfcConfigs.find(function(x) { return x.id === configId; });
        if (!config) return;
        var importOverride = {};
        document.querySelectorAll('#rfc-execute-params input[data-param]').forEach(function(inp) {
            if (inp.value.trim()) importOverride[inp.dataset.param] = inp.value.trim();
        });
        var executeResultTable = (document.getElementById('rfc-result-table-select') || {}).value || null;
        var btn = document.getElementById('btn-rfc-execute');
        setLoading(btn, true);
        toast('rfc-execute-msg', '正在执行...', false);
        document.getElementById('rfc-result').innerHTML = '<div class="loading">正在执行RFC调用...</div>';
        document.getElementById('rfc-result-card').style.display = '';
        document.getElementById('rfc-upload-card').style.display = 'none';
        api('POST', '/api/rfc/configs/' + configId + '/execute', {
            client_id: clientId || undefined,
            import_params_override: Object.keys(importOverride).length ? importOverride : undefined,
            tables_params_override: undefined,
            result_table: executeResultTable
        }).then(function(res) {
            setLoading(btn, false);
            if (res.success) {
                var tables = res.tables || {};
                var availableTables = res.available_tables || Object.keys(tables);
                var initTable = res.selected_table || availableTables[0] || null;
                window._rfcUploadState = {
                    config: config,
                    rfc_name: res.rfc_name,
                    tables: tables,
                    availableTables: availableTables,
                    selectedTable: initTable,
                    tableData: tables[initTable] || { fields: [], rows: [] },
                    target_table: res.target_table || '',
                    key_fields: res.key_fields || [],
                    sync_mode: res.sync_mode || 'merge',
                    import_params: config.import_params || {},
                    tables_params: config.tables_params || {},
                    data_token: res.data_token || '',
                    field_descriptions: res.field_descriptions || config.field_descriptions || {}
                };
                renderRfcResultTable();
                var uploadBtn = document.getElementById('btn-rfc-start-upload');
                if (uploadBtn) uploadBtn.disabled = false;
                var exportBtn = document.getElementById('btn-rfc-export');
                if (exportBtn) exportBtn.disabled = false;
                toast('rfc-execute-msg', '执行成功', false);
            } else {
                toast('rfc-execute-msg', res.message || '执行失败', true);
                document.getElementById('rfc-result').innerHTML = '<div class="empty">执行失败</div>';
                window._rfcUploadState = null;
            }
        }).catch(function(e) { setLoading(btn, false); toast('rfc-execute-msg', e.message || '请求失败', true); });
    }

    function renderRfcResultTable() {
        var s = window._rfcUploadState;
        if (!s) return;
        var sel = s.selectedTable;
        var tableData = s.tableData || {};
        var tabsHtml = '';
        if (s.availableTables && s.availableTables.length > 1) {
            tabsHtml = '<div style="margin-bottom:10px;">';
            s.availableTables.forEach(function(tn) {
                var active = tn === sel ? 'font-weight:bold;color:#1976D2;border-bottom:2px solid #1976D2;' : 'color:#666;';
                tabsHtml += '<span class="rfc-table-tab" data-table="' + esc(tn) + '" ' +
                    'style="cursor:pointer;padding:4px 12px;margin-right:4px;font-size:13px;display:inline-block;' + active + '">' +
                    esc(tn) + '</span>';
            });
            tabsHtml += '</div>';
        }
        var fields = tableData.fields || [];
        var rows = tableData.rows || [];
        var total = tableData.total || rows.length;
        var hasMore = tableData.has_more || false;
        var h = tabsHtml;
        h += '<div style="margin-bottom:8px;">';
        h += '<select id="rfc-result-table-select" style="font-size:13px;padding:3px 6px;min-width:160px;" onchange="switchRfcResultTable(this.value)">';
        (s.availableTables || []).forEach(function(tn) {
            h += '<option value="' + esc(tn) + '"' + (tn === sel ? ' selected' : '') + '>' + esc(tn) + '</option>';
        });
        h += '</select> ';
        h += '<span id="rfc-result-count" style="font-size:13px;color:#666;">共 ' + total + ' 条' + (hasMore ? '（前200条）' : '') + '</span>';
        h += '</div>';
        h += '<div class="table-container"><table><thead><tr><th>#</th>';
        var fdesc = s.field_descriptions || {};
        fields.forEach(function(f) { var d = fdesc[f] || ''; h += '<th>' + esc(f) + (d ? ' ' + esc(d) : '') + '</th>'; });
        h += '</tr></thead><tbody>';
        var maxShow = Math.min(rows.length, 200);
        for (var i = 0; i < maxShow; i++) {
            h += '<tr><td>' + (i + 1) + '</td>';
            fields.forEach(function(f) { h += '<td>' + esc(rows[i][f]) + '</td>'; });
            h += '</tr>';
        }
        h += '</tbody></table></div>';
        document.getElementById('rfc-result').innerHTML = h;
        document.querySelectorAll('.rfc-table-tab').forEach(function(tab) {
            tab.onclick = function() { switchRfcResultTable(tab.dataset.table); };
        });
        document.getElementById('rfc-upload-card').style.display = '';
        document.getElementById('rfc-upload-target').value = s.target_table || '';
        document.getElementById('rfc-upload-sync-mode').value = s.sync_mode || 'merge';
        var keyDiv = document.getElementById('rfc-upload-key-fields');
        if (keyDiv) {
            var checkedKeys = s.key_fields || [];
            keyDiv.innerHTML = fields.map(function(f) {
                var checked = checkedKeys.indexOf(f) >= 0 ? 'checked' : '';
                return '<label style="margin-right:10px;font-size:12px;"><input type="checkbox" class="rfc-key-field" value="' + esc(f) + '" ' + checked + '> ' + esc(f) + '</label>';
            }).join('');
        }
    }

    function switchRfcResultTable(newTable) {
        if (!window._rfcUploadState) return;
        var tables = window._rfcUploadState.tables || {};
        window._rfcUploadState.selectedTable = newTable;
        window._rfcUploadState.tableData = tables[newTable] || { fields: [], rows: [] };
        renderRfcResultTable();
    }

    function startRfcUpload() {
        var s = window._rfcUploadState;
        if (!s) { toast('rfc-upload-msg', '请先执行RFC调用', true); return; }
        var clientId = document.getElementById('rfc-execute-client-id').value;
        var targetTable = document.getElementById('rfc-upload-target').value.trim();
        if (!targetTable) { toast('rfc-upload-msg', '请输入目标表名', true); return; }
        var keyFields = [];
        document.querySelectorAll('.rfc-key-field:checked').forEach(function(cb) {
            keyFields.push(cb.value);
        });
        var syncMode = document.getElementById('rfc-upload-sync-mode').value;
        var total = s.tableData ? (s.tableData.total || (s.tableData.rows || []).length) : 0;
        if (!confirm('确定上传到 [' + targetTable + ']？约 ' + total + ' 条')) return;
        var btn = document.getElementById('btn-rfc-start-upload');
        setLoading(btn, true);
        api('POST', '/api/rfc/upload', {
            rfc_name: s.rfc_name,
            client_id: clientId,
            import_params: s.import_params || {},
            tables_params: s.tables_params || {},
            target_table: targetTable,
            selected_fields: [],
            result_table: s.selectedTable || '',
            key_fields: keyFields,
            sync_mode: syncMode,
            data_token: s.data_token || ''
        }).then(function(res) {
            setLoading(btn, false);
            if (res.success && res.task_id) {
                window._rfcUploadTaskId = res.task_id;
                openRfcProgress();
            } else {
                toast('rfc-upload-msg', res.message || '启动失败', true);
            }
        }).catch(function(e) { setLoading(btn, false); toast('rfc-upload-msg', e.message || '请求失败', true); });
    }

    function openRfcProgress() {
        var m = document.getElementById('progress-modal');
        document.getElementById('progress-title').textContent = 'RFC 上传进度';
        document.getElementById('progress-phase').textContent = 'Initializing...';
        document.getElementById('progress-bar').style.width = '0%';
        document.getElementById('progress-bar').textContent = '0%';
        document.getElementById('progress-inserted').textContent = '0';
        document.getElementById('progress-final-msg').style.display = 'none';
        document.getElementById('progress-close-btn').style.display = 'none';
        document.getElementById('progress-cancel-btn').style.display = 'inline-block';
        m.style.display = 'flex';
        pollRfcProgress();
    }

    function pollRfcProgress() {
        if (!window._rfcUploadTaskId) return;
        api('GET', '/api/rfc/upload/progress/' + window._rfcUploadTaskId).then(function(t) {
            document.getElementById('progress-phase').textContent = t.phase || '';
            document.getElementById('progress-bar').style.width = t.progress + '%';
            document.getElementById('progress-bar').textContent = t.progress + '%';
            // C6 — show "processed" (canonical), fall back to legacy total_inserted
            var processed = t.total_processed != null ? t.total_processed : (t.total_inserted || 0);
            document.getElementById('progress-inserted').textContent = processed;
            if (t.status === 'completed') {
                // C6 — prefer server's mode-aware message; fall back to client-side template
                var mode = t.mode || 'merge';
                var msg;
                if (t.result && t.result.message) {
                    msg = t.result.message;
                } else if (mode === 'replace') {
                    msg = '替换完成：删除 ' + (t.total_deleted || 0) + ' 条，插入 ' + (t.total_inserted || 0) + ' 条';
                } else {
                    msg = '同步完成：处理 ' + processed + ' 条记录（merge 模式，插入+更新合计）';
                }
                document.getElementById('progress-final-msg').textContent = msg;
                document.getElementById('progress-final-msg').style.display = '';
                document.getElementById('progress-cancel-btn').style.display = 'none';
                document.getElementById('progress-close-btn').style.display = 'inline-block';
                if (window._rfcPollTimer) { clearTimeout(window._rfcPollTimer); window._rfcPollTimer = null; }
            } else if (t.status === 'error') {
                document.getElementById('progress-final-msg').textContent = '错误: ' + (t.error || '未知错误');
                document.getElementById('progress-final-msg').style.display = '';
                document.getElementById('progress-cancel-btn').style.display = 'none';
                document.getElementById('progress-close-btn').style.display = 'inline-block';
                if (window._rfcPollTimer) { clearTimeout(window._rfcPollTimer); window._rfcPollTimer = null; }
            } else {
                window._rfcPollTimer = setTimeout(pollRfcProgress, 2000);
            }
        }).catch(function() { window._rfcPollTimer = setTimeout(pollRfcProgress, 3000); });
    }

    // ── RFC Export Excel ─────────────────────────────────────────────────────

    function exportRfcToExcel() {
        var s = window._rfcUploadState;
        if (!s || !s.data_token) { toast('rfc-upload-msg', '请先执行RFC调用', true); return; }
        var total = s.tableData ? (s.tableData.total || (s.tableData.rows || []).length) : 0;
        if (!confirm('导出 ' + total + ' 条记录到 Excel？')) return;
        var btn = document.getElementById('btn-rfc-export');
        setLoading(btn, true);
        var xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/rfc/export', true);
        xhr.setRequestHeader('Content-Type', 'application/json');
        xhr.responseType = 'blob';
        xhr.onload = function() {
            setLoading(btn, false);
            if (xhr.status === 200) {
                var blob = xhr.response;
                var url = window.URL.createObjectURL(blob);
                var a = document.createElement('a');
                a.href = url;
                var d = xhr.getResponseHeader('Content-Disposition') || '';
                var m = d.match(/filename\*?=UTF-8''(.+)/);
                a.download = m ? decodeURIComponent(m[1]) : 'rfc_export.xlsx';
                document.body.appendChild(a); a.click(); a.remove();
                window.URL.revokeObjectURL(url);
                toast('rfc-upload-msg', '导出完成', false);
            } else { toast('rfc-upload-msg', '导出失败', true); }
        };
        xhr.onerror = function() { setLoading(btn, false); toast('rfc-upload-msg', '网络错误', true); };
        xhr.send(JSON.stringify({ data_token: s.data_token, result_table: s.selectedTable || '' }));
    }

    // ── RFC Task Management ──────────────────────────────────────────────────

    function loadRfcTasks() {
        Promise.all([
            new Promise(function(resolve) { api('GET', '/api/rfc/scheduled-tasks').then(resolve).catch(function() { resolve([]); }); }),
            new Promise(function(resolve) { api('GET', '/api/rfc/tasks/once').then(resolve).catch(function() { resolve([]); }); })
        ]).then(function(results) {
            var sched = results[0] || [], once = results[1] || [], all = [];
            sched.forEach(function(t) { t._type = '定时'; all.push(t); });
            once.forEach(function(t) { t._type = '临时'; all.push(t); });
            window._rfcTasks = all;
            renderRfcTaskList();
        });
    }

    function renderRfcTaskList() {
        var tbody = document.getElementById('rfc-tasks-body');
        if (!tbody) return;
        var tasks = window._rfcTasks || [];
        if (tasks.length === 0) { tbody.innerHTML = '<tr><td colspan="7" class="empty">暂无任务</td></tr>'; return; }
        tbody.innerHTML = tasks.map(function(t) {
            var st = t.enabled === false ? '<span style="color:#999;">禁用</span>' : '<span style="color:green;">启用</span>';
            if (t.status === 'error') st = '<span style="color:#f44336;">失败</span>';
            if (t.status === 'completed') st = '<span style="color:green;">完成</span>';
            return '<tr><td>' + esc(t.name) + '</td><td>' + esc(t._type) + '</td>' +
                '<td style="font-size:12px;">' + esc((t.rfc_config_id||'').substring(0,8)) + '</td>' +
                '<td>' + (t.output_mode==='export'?'导出Excel':'上传数据库') + '</td>' +
                '<td style="font-size:12px;">' + esc((t.run_datetime||t.next_run||'-').replace('T',' ')) + '</td>' +
                '<td>' + st + '</td><td>' +
                (t._type==='定时'?'<button class="btn-mini" data-rfc-run="'+t.id+'">执行</button> ':'') +
                (t._type==='临时'?'<button class="btn-mini btn-danger" data-rfc-once-del="'+t.id+'">取消</button> ':'') +
                '<button class="btn-mini btn-danger" data-rfc-task-del="'+t.id+'">删除</button></td></tr>';
        }).join('');
        tbody.querySelectorAll('[data-rfc-run]').forEach(function(b) { b.onclick = function() { runRfcSchedNow(b.dataset.rfcRun); }; });
        tbody.querySelectorAll('[data-rfc-once-del]').forEach(function(b) { b.onclick = function() { cancelRfcOnceTask(b.dataset.rfcOnceDel); }; });
        tbody.querySelectorAll('[data-rfc-task-del]').forEach(function(b) { b.onclick = function() { deleteRfcTask(b.dataset.rfcTaskDel); }; });
    }

    function openRfcTaskModal(type) {
        document.getElementById('rfc-task-modal-title').textContent = type === 'sched' ? '新建定时任务' : '新建临时任务';
        document.getElementById('rfc-task-edit-id').value = '';
        document.getElementById('rfc-task-name').value = '';
        document.getElementById('rfc-task-sched-type').value = type === 'sched' ? 'daily' : 'once';
        document.getElementById('rfc-task-hour').value = '2';
        document.getElementById('rfc-task-minute').value = '0';
        document.getElementById('rfc-task-output-mode').value = 'upload';
        document.getElementById('rfc-task-target-table').value = '';
        document.getElementById('rfc-task-weekday').value = 'mon';
        document.getElementById('rfc-task-dom').value = '1';
        var today = new Date();
        document.getElementById('rfc-task-once-date').value = today.toISOString().slice(0, 10);
        document.getElementById('rfc-task-once-time').value = '02:00';
        toggleRfcTaskFields();
        loadRfcConfigsForTask();
        document.getElementById('rfc-task-msg').style.display = 'none';
        document.getElementById('rfc-task-modal').style.display = 'flex';
    }

    function closeRfcTaskModal() { document.getElementById('rfc-task-modal').style.display = 'none'; }

    function toggleRfcTaskFields() {
        var type = document.getElementById('rfc-task-sched-type').value;
        var mode = document.getElementById('rfc-task-output-mode').value;
        // Toggle table rows by ID
        var show = function(id, visible) { var el = document.getElementById(id); if (el) el.style.display = visible ? '' : 'none'; };
        show('rfc-task-weekday-row', type === 'weekly');
        show('rfc-task-dom-row', type === 'monthly');
        show('rfc-task-datetime-row', type === 'once');
        show('rfc-task-target-row', mode === 'upload');
        show('rfc-task-export-dir-row', mode === 'export');
        show('rfc-task-time-row', type !== 'once');
    }

    function loadRfcConfigsForTask() {
        api('GET', '/api/rfc/configs').then(function(cfgs) {
            var sel = document.getElementById('rfc-task-config-id');
            if (!sel) return;
            sel.innerHTML = '<option value="">-- 选择配置 --</option>' + (cfgs||[]).map(function(c) { return '<option value="'+c.id+'">'+esc(c.name)+' ('+esc(c.rfc_name)+')</option>'; }).join('');
        });
    }

    function saveRfcTask() {
        var name = document.getElementById('rfc-task-name').value.trim();
        var cfgId = document.getElementById('rfc-task-config-id').value;
        var mode = document.getElementById('rfc-task-output-mode').value;
        var type = document.getElementById('rfc-task-sched-type').value;
        var exportDir = document.getElementById('rfc-task-export-dir').value.trim();
        if (!name) { toast('rfc-task-msg','请输入任务名称',true); return; }
        if (!cfgId) { toast('rfc-task-msg','请选择RFC配置',true); return; }
        if (type === 'once') {
            var onceDate = document.getElementById('rfc-task-once-date').value.trim();
            var onceTime = document.getElementById('rfc-task-once-time').value.trim();
            if (!onceDate) { toast('rfc-task-msg','请选择执行日期',true); return; }
            if (!onceTime) { toast('rfc-task-msg','请选择执行时间',true); return; }
            var dt = onceDate + ' ' + onceTime + ':00';
            api('POST','/api/rfc/tasks/once',{name:name,rfc_config_id:cfgId,run_datetime:dt,output_mode:mode,target_table_override:mode==='upload'?document.getElementById('rfc-task-target-table').value.trim():'',export_dir:exportDir||null}).then(function(r){if(r.success){toast('rfc-task-msg','已创建',false);closeRfcTaskModal();loadRfcTasks();}else{toast('rfc-task-msg',r.message||'失败',true);}}).catch(function(e){toast('rfc-task-msg',e.message||'失败',true);});
        } else {
            var h = parseInt(document.getElementById('rfc-task-hour').value)||2;
            var m = parseInt(document.getElementById('rfc-task-minute').value)||0;
            api('POST','/api/rfc/scheduled-tasks',{name:name,rfc_config_id:cfgId,schedule_type:type,hour:h,minute:m,week_day:type==='weekly'?document.getElementById('rfc-task-weekday').value:null,day_of_month:type==='monthly'?parseInt(document.getElementById('rfc-task-dom').value)||1:null,output_mode:mode,export_dir:exportDir||null}).then(function(r){if(r.id){toast('rfc-task-msg','已创建',false);closeRfcTaskModal();loadRfcTasks();}else{toast('rfc-task-msg',r.message||'失败',true);}}).catch(function(e){toast('rfc-task-msg',e.message||'失败',true);});
        }
    }

    function runRfcSchedNow(id) { if(!confirm('立即执行？'))return; api('POST','/api/rfc/scheduled-tasks/'+id+'/run').then(function(r){toast('rfc-task-msg',r.message||'已提交',!r.success);setTimeout(loadRfcTasks,3000);}); }
    function cancelRfcOnceTask(id) { if(!confirm('确定取消？'))return; api('DELETE','/api/rfc/tasks/once/'+id).then(function(r){if(r.success){toast('rfc-task-msg','已取消',false);loadRfcTasks();}}); }
    function deleteRfcTask(id) { if(!confirm('确定删除？'))return; api('DELETE','/api/rfc/scheduled-tasks/'+id).then(function(r){if(r.success){toast('rfc-task-msg','已删除',false);loadRfcTasks();return;}api('DELETE','/api/rfc/tasks/once/'+id).then(function(r2){if(r2.success){toast('rfc-task-msg','已删除',false);loadRfcTasks();}else{toast('rfc-task-msg','失败',true);}});}); }

    // ── RFC Event Listeners ──
    var els = {};
    els.rfcSearch = document.getElementById('rfc-config-search');
    if (els.rfcSearch) els.rfcSearch.addEventListener('input', loadRfcConfigs);
    els.btnRfcNew = document.getElementById('btn-rfc-new');
    if (els.btnRfcNew) els.btnRfcNew.addEventListener('click', function() { openRfcConfigModal(null); });
    // btn-rfc-discover uses onclick in HTML
    // save/cancel use onclick attributes in HTML
    els.configSearch = document.getElementById('rfc-config-search');
    if (els.configSearch) els.configSearch.addEventListener('input', function() { renderRfcConfigList(window._rfcConfigs); });
    els.execCfg = document.getElementById('rfc-execute-config-id');
    if (els.execCfg) els.execCfg.addEventListener('change', onRfcConfigSelect);
    els.btnExec = document.getElementById('btn-rfc-execute');
    if (els.btnExec) els.btnExec.addEventListener('click', executeRfcConfig);
    // Old btn-rfc-upload removed - replaced by btn-rfc-start-upload in HTML

    // Expose modal functions on window for onclick attributes
    window.openRfcConfigModal = openRfcConfigModal;
    window.discoverRfcForConfig = discoverRfcForConfig;
    window.closeRfcConfigModal = closeRfcConfigModal;
    window.closeRfcTaskModal = closeRfcTaskModal;
    window.exportRfcToExcel = exportRfcToExcel;
    window.saveRfcConfig = saveRfcConfig;

    els.btnStartUpload = document.getElementById('btn-rfc-start-upload');
    if (els.btnStartUpload) els.btnStartUpload.addEventListener('click', startRfcUpload);

    // RFC Export
    var btnExport = document.getElementById('btn-rfc-export');
    if (btnExport) btnExport.addEventListener('click', exportRfcToExcel);

    // RFC Task Buttons
    var btnSchedNew = document.getElementById('btn-rfc-sched-new');
    if (btnSchedNew) btnSchedNew.addEventListener('click', function() { openRfcTaskModal('sched'); });
    var btnOnceNew = document.getElementById('btn-rfc-once-new');
    if (btnOnceNew) btnOnceNew.addEventListener('click', function() { openRfcTaskModal('once'); });
    var btnTaskSave = document.getElementById('btn-rfc-task-save');
    if (btnTaskSave) btnTaskSave.addEventListener('click', saveRfcTask);

    // Task modal field toggles
    var schedType = document.getElementById('rfc-task-sched-type');
    if (schedType) schedType.addEventListener('change', toggleRfcTaskFields);
    var outputMode = document.getElementById('rfc-task-output-mode');
    if (outputMode) outputMode.addEventListener('change', toggleRfcTaskFields);

    // ── Table Configs Page event listeners ──────────────────────────────────
    var btnFetchFields = document.getElementById('btn-fetch-sap-fields');
    if (btnFetchFields) btnFetchFields.addEventListener('click', fetchSapFields);
    var btnFieldsVisible = document.getElementById('btn-fields-select-visible');
    if (btnFieldsVisible) btnFieldsVisible.addEventListener('click', selectVisibleFields);
    var btnFieldsClear = document.getElementById('btn-fields-clear');
    if (btnFieldsClear) btnFieldsClear.addEventListener('click', clearFieldSelection);

    // WHERE builder
    var btnWhereAdd = document.getElementById('btn-where-add');
    if (btnWhereAdd) btnWhereAdd.addEventListener('click', function() { addWhereRow(); });
    var btnWhereBuild = document.getElementById('btn-where-build');
    if (btnWhereBuild) btnWhereBuild.addEventListener('click', function() {
        document.getElementById('tbl-where').value = buildWhereTemplate();
        document.getElementById('tbl-where-preview').style.display = '';
        document.getElementById('tbl-where-preview').textContent = 'Generated: ' + document.getElementById('tbl-where').value;
        toast('tbl-msg', 'WHERE已生成', false);
    });
    var btnWhereParse = document.getElementById('btn-where-parse');
    if (btnWhereParse) btnWhereParse.addEventListener('click', function() {
        parseWhereTemplate(document.getElementById('tbl-where').value.trim());
    });

    // Sync page: config change triggers param rendering
    var syncCfg = document.getElementById('sync-config-id');
    if (syncCfg) syncCfg.addEventListener('change', renderSyncParamInputs);

    // Sync page: export button
    var btnSyncExport = document.getElementById('btn-sync-export');
    if (btnSyncExport) btnSyncExport.addEventListener('click', doSyncExportExcel);

    // Table config execute card
    var tblExecConfig = document.getElementById('tbl-execute-config-id');
    if (tblExecConfig) tblExecConfig.addEventListener('change', onTblExecuteConfigChange);
    var tblExecClient = document.getElementById('tbl-execute-client-id');
    if (tblExecClient) tblExecClient.addEventListener('change', updateTblExecuteActionState);
    var btnTblPreview = document.getElementById('btn-tbl-preview');
    if (btnTblPreview) btnTblPreview.addEventListener('click', doTblPreview);
    var btnTblUpload = document.getElementById('btn-tbl-upload');
    if (btnTblUpload) btnTblUpload.addEventListener('click', doTblUpload);
    var btnTblExport = document.getElementById('btn-tbl-export');
    if (btnTblExport) btnTblExport.addEventListener('click', doTblExportExcel);

    // Load field-discovery clients when tables page is shown
    loadTblFieldClients();

})();
