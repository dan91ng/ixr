const IXR_CONFIG = JSON.parse(document.getElementById('ixr-config').textContent);
let clientsCache = [];
let bindingCatalogSignature = '';
let bindingCatalogVersion = 0;
let nodesCache = [];
let currentInboundPort = '';
let frontEntryHost = IXR_CONFIG.frontEntryHost;
let addNodePending = false;
const SUB_URL = IXR_CONFIG.subscriptionUrl;
const SURGE_SUB_URL = SUB_URL + '&format=surge';

// 剪贴板复制，使用 stopPropagation 阻止冒泡触发弹窗
function copyText(event, text) {
    event.stopPropagation();
    navigator.clipboard.writeText(text).then(() => {
        showToast('UUID 已成功复制到剪贴板', 'success');
    }).catch(err => {
        showToast('复制失败，请手动选择复制', 'error');
    });
}

function encodeBase64Utf8(text) {
    return btoa(unescape(encodeURIComponent(text)));
}

function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>'"]/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#039;','"':'&quot;'}[character]));
}

function copyNodeConfig(event, tag) {
    event.stopPropagation();
    const node = nodesCache.find(n => n.tag === tag);
    if (!node) return showToast('未找到对应落地节点', 'error');
    if (!node.is_ix_route) return showToast('该节点当前仅用于 IXR 调度，请先在节点编辑中启用 IX 线路', 'error');
    if (!node.frontend_uuid) return showToast('请先为该落地节点绑定前端用户', 'error');

    const config = {
        v: "2",
        ps: `HKIX|${node.tag}-${node.config_ip}`,
        add: frontEntryHost,
        port: String(currentInboundPort || "10183"),
        id: node.frontend_uuid,
        aid: "0",
        scy: "auto",
        net: "tcp",
        type: "none",
        host: "",
        path: "",
        tls: "",
        sni: "",
        alpn: "",
        fp: "",
        insecure: "0"
    };
    const link = `vmess://${encodeBase64Utf8(JSON.stringify(config, null, 2))}`;
    navigator.clipboard.writeText(link).then(() => {
        showToast(`已复制 ${node.tag} 的本地客户端配置`, 'success');
    }).catch(err => {
        showToast('复制失败，请手动选择复制', 'error');
    });
}

function copySubscriptionUrl() {
    openSubscriptionModal();
}

function openSubscriptionModal() {
    const modal = document.getElementById('subscriptionModal');
    const card = document.getElementById('subscriptionModalCard');
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    setTimeout(() => { modal.classList.remove('opacity-0'); card.classList.add('modal-enter'); }, 10);
}

function closeSubscriptionModal() {
    const modal = document.getElementById('subscriptionModal');
    const card = document.getElementById('subscriptionModalCard');
    modal.classList.add('opacity-0');
    card.classList.remove('modal-enter');
    setTimeout(() => { modal.classList.add('hidden'); modal.classList.remove('flex'); }, 250);
}

function copyVmessSubscription() {
    copySubscriptionLink(SUB_URL, 'VMess');
}

function copySurgeSubscription() {
    copySubscriptionLink(SURGE_SUB_URL, 'Surge');
}

function copySubscriptionLink(url, label) {
    navigator.clipboard.writeText(url).then(() => {
        closeSubscriptionModal();
        showToast(label + ' 订阅链接已复制');
    }).catch(() => showToast('复制失败，请手动选择复制', 'error'));
}

function wait(milliseconds) {
    return new Promise(resolve => setTimeout(resolve, milliseconds));
}

async function requestJson(url, options = {}) {
    let response;
    try {
        response = await apiFetch(url, {
            cache: 'no-store',
            credentials: 'same-origin',
            ...options
        });
    } catch (error) {
        const networkError = new Error('连接短暂中断');
        networkError.cause = error;
        networkError.isNetworkError = true;
        throw networkError;
    }
    const responseText = await response.text();
    let payload;
    try {
        payload = responseText ? JSON.parse(responseText) : {};
    } catch (error) {
        const responseError = new Error(`接口返回异常 (${response.status})`);
        responseError.status = response.status;
        throw responseError;
    }
    if (!response.ok || payload.success === false) {
        const responseError = new Error(payload.error || payload.message || `请求失败 (${response.status})`);
        responseError.status = response.status;
        responseError.payload = payload;
        throw responseError;
    }
    return payload;
}

function vmessNodeTag(uri) {
    try {
        if (!uri.startsWith('vmess://')) return '';
        let encoded = uri.slice(8).trim().replace(/-/g, '+').replace(/_/g, '/');
        encoded += '='.repeat((4 - encoded.length % 4) % 4);
        const bytes = Uint8Array.from(atob(encoded), character => character.charCodeAt(0));
        const payload = JSON.parse(new TextDecoder('utf-8').decode(bytes));
        return String(payload.ps || '').replace(/[^A-Za-z0-9_-]+/g, '');
    } catch (error) {
        return '';
    }
}

async function loadData() {
    const response = await apiFetch(`?api=get_data&_=${Date.now()}`, {
        cache: 'no-store',
        credentials: 'same-origin'
    });
    const res = await response.json();
    if (!response.ok) throw new Error(res.error || `加载节点数据失败 (${response.status})`);
    clientsCache = res.clients;
    const catalogSignature = JSON.stringify(clientsCache.map(client => client.email));
    if (catalogSignature !== bindingCatalogSignature) {
        bindingCatalogSignature = catalogSignature;
        bindingCatalogVersion += 1;
    }
    nodesCache = res.nodes;
    currentInboundPort = res.inbound_port;
    frontEntryHost = res.front_entry_host || frontEntryHost;
    document.getElementById('inboundPort').textContent = res.inbound_port;
    document.getElementById('frontEntryHost').textContent = frontEntryHost;
    const frontHostInput = document.getElementById('frontEntryHostInput');
    if (frontHostInput) frontHostInput.value = frontEntryHost;
    const portInput = document.getElementById('sharedInboundPortInput');
    if (portInput) portInput.value = res.inbound_port || '';

    const metric = (id, value) => { const el = document.getElementById(id); if (el) el.textContent = value; };
    metric('ixNodeCount', (res.nodes || []).length);
    metric('ixRouteCount', res.ix_route_count ?? (res.nodes || []).filter(node => node.is_ix_route).length);
    metric('ixrOnlyCount', res.ixr_only_count ?? (res.nodes || []).filter(node => !node.is_ix_route).length);
    metric('ixClientCount', (res.clients || []).length);
    metric('ixInboundMetric', res.inbound_port || '--');

    const emailCounts = {};
    const bindings = res.bindings || {};
    Object.values(bindings).forEach(email => { if (email) emailCounts[email] = (emailCounts[email] || 0) + 1; });

    const nodeRows = (res.nodes || []).map(node => {
        const tagKey = encodeURIComponent(node.tag).replace(/'/g, '%27');
        const currentBinding = bindings[node.tag] || '';
        const isDuplicate = currentBinding !== '' && emailCounts[currentBinding] > 1;
        const options = currentBinding ? `<option value="${escapeHtml(currentBinding)}" selected>${escapeHtml(currentBinding)}</option>` : '';

        const selectClasses = isDuplicate
            ? 'border-red-300 focus:ring-red-500 bg-red-50 text-red-700'
            : 'border-slate-200 focus:ring-indigo-500 bg-slate-50 text-slate-700 hover:bg-white';

        const warningMsg = isDuplicate ? `<div class="text-xs text-red-500 mt-2 font-medium flex items-center"><i class="fa-solid fa-triangle-exclamation mr-1.5"></i>已绑定其他节点</div>` : '';

        const exitIpStatus = String(node.exit_ip || '待探测');
        const probeTime = node.checked_at ? new Date(node.checked_at * 1000).toLocaleTimeString('zh-CN') : '';
        const probeNote = probeTime ? `${node.stale ? '过期快照' : '最近探测'} ${probeTime}` : '等待后台探测';
        const isError = exitIpStatus.includes("超时") || exitIpStatus.includes("未分配") || exitIpStatus.includes("待探测");
        let statusDot = isError ? `<span class="w-2 h-2 rounded-full bg-red-500 mr-1.5 animate-pulse"></span>` : `<span class="w-2 h-2 rounded-full bg-emerald-500 mr-1.5"></span>`;
        let exitIpColor = isError ? "text-slate-500" : "text-emerald-600 font-bold";
        let probeClass = node.probe_result === '一致' ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : (node.probe_result === '不一致' ? 'bg-red-50 text-red-700 border-red-200' : 'bg-slate-100 text-slate-500 border-slate-200');
        const typeBadge = node.is_ix_route
            ? '<span class="node-type-badge ix"><i class="fa-solid fa-route"></i>IX 线路</span>'
            : '<span class="node-type-badge ixr"><i class="fa-solid fa-shuffle"></i>IXR 专用</span>';
        const bindingControl = node.is_ix_route ? `
            <select onfocus="populateBindingOptions(this)" onpointerdown="populateBindingOptions(this)" onchange="updateBinding(decodeURIComponent('${tagKey}'), this.value)" class="border rounded-xl block w-full px-3 py-2 outline-none transition cursor-pointer text-sm font-medium ${selectClasses}">
                <option value="">-- 未绑定 (阻断连接) --</option>
                ${options}
            </select>
            ${warningMsg}` : `
            <div class="rounded-xl border border-blue-100 bg-blue-50 px-3 py-3 text-sm text-blue-700">
                <div class="font-bold"><i class="fa-solid fa-shuffle mr-1.5"></i>仅参与 IXR 出口调度</div>
                <button type="button" onclick="promoteNode(decodeURIComponent('${tagKey}'))" class="mt-2 text-xs font-bold text-indigo-600 hover:text-indigo-800">启用 IX 线路</button>
            </div>`;

        return `<tr data-key="${escapeHtml(node.tag)}" class="hover:bg-indigo-50/60 transition-colors cursor-pointer group border-b border-transparent hover:border-indigo-100" onclick="copyNodeConfig(event, decodeURIComponent('${tagKey}'))">
            <td class="px-5 py-4 whitespace-nowrap">
                <div class="flex items-center gap-2 mb-1">${typeBadge}<span class="text-xs text-slate-400 font-mono">${escapeHtml(node.network || 'tcp')}${node.tls ? '+' + escapeHtml(node.tls) : ''}</span></div>
                <div class="font-bold text-slate-800 text-[15px] group-hover:text-indigo-600 hover:bg-indigo-100 inline-block px-1.5 py-1 rounded transition-colors -ml-1.5" onclick="event.stopPropagation(); openNodeModal(decodeURIComponent('${tagKey}'))" title="点击编辑完整出口配置">${escapeHtml(node.tag)}</div>
                <div class="font-mono text-[12px] text-slate-500 mt-1 opacity-80">
                    <span class="hover:text-indigo-600 hover:bg-indigo-100 px-1.5 py-1 rounded transition-colors -ml-1.5 inline-block" onclick="copyText(event, '${escapeHtml(node.uuid)}')" title="点击仅复制落地 UUID">${escapeHtml(node.uuid)}</span>
                </div>
            </td>
            <td class="px-5 py-4 whitespace-nowrap text-sm">
                <div class="text-slate-500 mb-1.5 flex items-center">
                    <i class="fa-solid fa-arrow-right-to-bracket text-slate-300 mr-2 w-4"></i>
                    <span class="font-mono">${escapeHtml(node.config_ip)}:${escapeHtml(node.config_port)} · <span class="font-bold text-slate-700">${escapeHtml(node.latency)}</span></span>
                </div>
                <div class="flex items-center text-sm">
                    <i class="fa-solid fa-globe text-slate-300 mr-2 w-4"></i>
                    ${statusDot}
                    <span class="font-mono ${exitIpColor}">${escapeHtml(exitIpStatus)}</span>
                    <span class="ml-2 px-2 py-0.5 rounded-full border text-[11px] font-bold ${probeClass}">${escapeHtml(node.probe_result)}</span>
                </div>
                <div class="text-xs text-slate-400 mt-2"><i class="fa-solid fa-magnifying-glass mr-1.5"></i>127.0.0.1:${escapeHtml(node.probe_port || '--')}</div>
                <div class="text-xs text-slate-400 mt-1">${escapeHtml(probeNote)}</div>
            </td>
            <td class="px-5 py-4" onclick="event.stopPropagation()">
                ${bindingControl}
            </td>
            <td class="px-5 py-4 text-center whitespace-nowrap" onclick="event.stopPropagation()">
                <button type="button" onclick="deleteNode(event, decodeURIComponent('${tagKey}'))" class="text-slate-400 hover:text-red-500 hover:bg-red-50 p-2.5 rounded-xl transition-all outline-none" title="彻底删除此节点">
                    <i class="fa-solid fa-trash-can"></i>
                </button>
            </td>
        </tr>`;
    });
    patchRows(document.getElementById('nodeTable'), nodeRows, '暂无出口节点');

    // 右侧列表：精准点击 UUID 进行复制，拦截弹窗冒泡
    patchRows(document.getElementById('clientTable'), res.clients.map(c => `
        <tr data-key="${escapeHtml(c.email)}" class="hover:bg-purple-50/60 transition-colors cursor-pointer group" onclick="openClientModal(decodeURIComponent('${encodeURIComponent(c.email).replace(/'/g, '%27')}'), decodeURIComponent('${encodeURIComponent(c.id).replace(/'/g, '%27')}'))" title="点击编辑用户信息">
            <td class="px-5 py-4 text-sm font-medium text-slate-700 whitespace-nowrap group-hover:text-purple-600 transition-colors">
                ${escapeHtml(c.email)}
            </td>
            <td class="px-5 py-4 font-mono text-[13px] text-slate-500 whitespace-nowrap opacity-80 group-hover:opacity-100 transition-opacity">
                <span class="hover:text-purple-600 hover:bg-purple-100 px-1.5 py-1 rounded transition-colors inline-block" onclick="copyText(event, decodeURIComponent('${encodeURIComponent(c.id).replace(/'/g, '%27')}'))" title="点击仅复制 UUID">${escapeHtml(c.id)}</span>
            </td>
        </tr>
    `), '暂无用户');
    if (res.refreshing && res.probe_task_id) scheduleProbeRefresh(res.probe_task_id);
    return res;
}

function setSelectValue(id, value) {
    const select = document.getElementById(id);
    const normalized = String(value ?? '');
    if (![...select.options].some(option => option.value === normalized)) select.add(new Option(normalized, normalized));
    select.value = normalized;
}

function syncNodeTypeControls() {
    const enabled = document.getElementById('modalEnableIx').checked;
    const badge = document.getElementById('modalNodeType');
    const frontWrap = document.getElementById('modalShowOnFrontWrap');
    const frontToggle = document.getElementById('modalShowOnFront');
    badge.className = `node-type-badge ${enabled ? 'ix' : 'ixr'}`;
    badge.innerHTML = enabled ? '<i class="fa-solid fa-route"></i>IX 线路' : '<i class="fa-solid fa-shuffle"></i>IXR 专用';
    frontToggle.disabled = !enabled;
    frontWrap.classList.toggle('opacity-50', !enabled);
}

function populateNodeModal(node, createMode=false) {
    document.getElementById('modalModeTitle').textContent = createMode ? '手动新增出口节点' : '编辑出口节点';
    document.getElementById('modalOldTag').value = createMode ? '' : (node.tag || '');
    document.getElementById('modalTag').value = node.tag || '';
    document.getElementById('modalProbePort').value = node.probe_port || '';
    document.getElementById('modalAddress').value = node.config_ip || '';
    document.getElementById('modalPort').value = node.config_port || '';
    document.getElementById('modalUuid').value = node.uuid || '';
    document.getElementById('modalAid').value = node.aid ?? 0;
    document.getElementById('modalSecurity').value = node.security || 'auto';
    setSelectValue('modalNetwork', node.network || 'tcp');
    document.getElementById('modalHeaderType').value = node.header_type || 'none';
    setSelectValue('modalTls', node.tls || '');
    setSelectValue('modalInsecure', String(node.insecure || '0') === '1' ? '1' : '0');
    document.getElementById('modalHost').value = node.host || '';
    document.getElementById('modalPath').value = node.path || '';
    document.getElementById('modalSni').value = node.sni || '';
    document.getElementById('modalAlpn').value = node.alpn || '';
    document.getElementById('modalFp').value = node.fp || '';
    document.getElementById('modalEnableIx').checked = createMode ? true : node.is_ix_route === true;
    document.getElementById('modalShowOnFront').checked = createMode ? true : node.show_on_front === true;
    syncNodeTypeControls();
    const m = document.getElementById('nodeModal'); const c = document.getElementById('nodeModalCard');
    m.classList.remove('hidden'); m.classList.add('flex');
    setTimeout(() => { m.classList.remove('opacity-0'); c.classList.add('modal-enter'); }, 10);
}

function openNodeModal(tag) {
    const node = nodesCache.find(item => item.tag === tag);
    if (!node) return showToast('未找到对应出口节点', 'error');
    populateNodeModal(node, false);
}

function openCreateNodeModal() {
    populateNodeModal({aid:0, security:'auto', network:'tcp', header_type:'none', tls:'', insecure:'0'}, true);
}

function promoteNode(tag) {
    openNodeModal(tag);
    document.getElementById('modalEnableIx').checked = true;
    document.getElementById('modalShowOnFront').checked = true;
    syncNodeTypeControls();
}

function closeNodeModal() {
    const m = document.getElementById('nodeModal'); const c = document.getElementById('nodeModalCard');
    m.classList.add('opacity-0'); c.classList.remove('modal-enter');
    setTimeout(() => { m.classList.add('hidden'); m.classList.remove('flex'); }, 300);
}

async function saveNodeModal() {
    const oldTag = document.getElementById('modalOldTag').value;
    const payload = {
        old_tag: oldTag,
        name: document.getElementById('modalTag').value.trim(),
        probe_port: document.getElementById('modalProbePort').value.trim(),
        address: document.getElementById('modalAddress').value.trim(),
        remote_port: document.getElementById('modalPort').value.trim(),
        id: document.getElementById('modalUuid').value.trim(),
        aid: document.getElementById('modalAid').value.trim(),
        security: document.getElementById('modalSecurity').value.trim(),
        network: document.getElementById('modalNetwork').value.trim(),
        header_type: document.getElementById('modalHeaderType').value.trim(),
        tls: document.getElementById('modalTls').value.trim(),
        insecure: document.getElementById('modalInsecure').value,
        host: document.getElementById('modalHost').value.trim(),
        path: document.getElementById('modalPath').value.trim(),
        sni: document.getElementById('modalSni').value.trim(),
        alpn: document.getElementById('modalAlpn').value.trim(),
        fp: document.getElementById('modalFp').value.trim(),
        enable_ix: document.getElementById('modalEnableIx').checked,
        show_on_front: document.getElementById('modalShowOnFront').checked
    };
    if (!payload.name) return showToast('出口名称不能为空', 'error');
    if (!payload.address) return showToast('服务器地址不能为空', 'error');
    if (!payload.remote_port) return showToast('远端端口不能为空', 'error');
    if (!payload.id) return showToast('用户 ID / UUID 不能为空', 'error');
    const button = document.getElementById('modalSaveButton');
    const originalHtml = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i>正在应用...';
    try {
        const action = oldTag ? 'edit_node' : 'create_node';
        const res = await requestJson(`?api=${action}&_=${Date.now()}`, {
            method: 'POST',
            headers: {'Accept':'application/json','Content-Type':'application/json'},
            body: JSON.stringify(payload)
        });
        closeNodeModal();
        showToast(res.message || '出口配置已保存');
        await loadData();
    } catch (error) {
        showToast(error.message || '出口配置保存失败', 'error');
    } finally {
        button.disabled = false;
        button.innerHTML = originalHtml;
    }
}

function openClientModal(email, uuid) {
    document.getElementById('modalClientEmailDisplay').textContent = email;
    document.getElementById('modalClientEmail').value = email;
    document.getElementById('modalClientUuid').value = uuid;
    const m = document.getElementById('clientModal'); const c = document.getElementById('clientModalCard');
    m.classList.remove('hidden'); m.classList.add('flex');
    setTimeout(() => { m.classList.remove('opacity-0'); c.classList.add('modal-enter'); }, 10);
}
function closeClientModal() {
    const m = document.getElementById('clientModal'); const c = document.getElementById('clientModalCard');
    m.classList.add('opacity-0'); c.classList.remove('modal-enter');
    setTimeout(() => { m.classList.add('hidden'); m.classList.remove('flex'); }, 300);
}
async function saveClientModal() {
    const email = document.getElementById('modalClientEmail').value;
    const newUuid = document.getElementById('modalClientUuid').value;
    closeClientModal();
    const res = await apiFetch('?api=edit_client_uuid', {method: 'POST', body: JSON.stringify({email: email, new_uuid: newUuid})}).then(r => r.json());
    if(res.success) { showToast(res.message); loadData(); } else showToast(res.error, "error");
}

function openPasswordModal() {
    ['currentPass', 'newPass', 'confirmPass'].forEach(id => document.getElementById(id).value = '');
    const m = document.getElementById('passwordModal'); const c = document.getElementById('passwordModalCard');
    m.classList.remove('hidden'); m.classList.add('flex');
    setTimeout(() => { m.classList.remove('opacity-0'); c.classList.add('modal-enter'); }, 10);
}
function closePasswordModal() {
    const m = document.getElementById('passwordModal'); const c = document.getElementById('passwordModalCard');
    m.classList.add('opacity-0'); c.classList.remove('modal-enter');
    setTimeout(() => { m.classList.add('hidden'); m.classList.remove('flex'); }, 300);
}
async function savePasswordModal() {
    const currentPass = document.getElementById('currentPass').value;
    const newPass = document.getElementById('newPass').value;
    const confirmPass = document.getElementById('confirmPass').value;
    if (!currentPass || !newPass || !confirmPass) return showToast('请完整填写密码', 'error');
    if (newPass !== confirmPass) return showToast('两次输入的新密码不一致', 'error');
    const res = await apiFetch('?api=change_password', {method: 'POST', body: JSON.stringify({current_pass: currentPass, new_pass: newPass, confirm_pass: confirmPass})}).then(r => r.json());
    if(res.success) { closePasswordModal(); showToast(res.message); } else showToast(res.error, "error");
}

// --- 其他原逻辑 ---
async function saveSharedInboundPort() {
    const input = document.getElementById('sharedInboundPortInput');
    const value = (input.value || '').trim();
    const port = Number(value);
    if (!/^\d+$/.test(value) || !Number.isInteger(port) || port < 1 || port > 65535)
        return showToast('监听端口必须为 1–65535 的整数', 'error');
    if (port === Number(currentInboundPort)) return showToast('端口未变更');
    if (!confirm(`将 Xray 共享监听端口修改为 ${port}？已有客户端及前置转发需要同步调整。`)) return;
    const button = document.getElementById('saveSharedInboundPortBtn');
    button.disabled = true;
    try {
        const response = await apiFetch('?api=edit_inbound_port', {
            method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({new_port: port})
        });
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || '保存端口失败');
        showToast(result.message); await loadData();
    } catch (error) { showToast(error.message, 'error'); }
    finally { button.disabled = false; }
}

async function editInboundPort() {
    const input = prompt(`修改主监听端口\n\n⚠️ 请确保服务器防火墙已放行新端口。\n\n输入 1-65535 之间的数字：`, currentInboundPort);
    if (input === null || input.trim() === '' || input.trim() == currentInboundPort) return;
    const res = await apiFetch('?api=edit_inbound_port', {method: 'POST', body: JSON.stringify({new_port: input.trim()})}).then(r => r.json());
    if(res.success) { showToast(res.message); loadData(); } else showToast(res.error, "error");
}

async function editFrontEntryHost() {
    const inputBox = document.getElementById('frontEntryHostInput');
    if (inputBox) {
        inputBox.focus();
        inputBox.select();
        showToast('已定位到连接地址设置，修改后点击保存地址');
        return;
    }
    const input = prompt(`修改导出 VMess 的连接地址\n\n只填写域名或 IP，不要带 https://、端口或路径。\n\n例如：your-forward-domain.com`, frontEntryHost);
    if (input === null || input.trim() === '' || input.trim() === frontEntryHost) return;
    await saveFrontEntryHost(input.trim());
}

async function saveFrontEntryHostFromInput() {
    const input = document.getElementById('frontEntryHostInput');
    if (!input) return;
    const value = input.value.trim();
    if (!value) return showToast('请先填写导出连接地址', 'error');
    if (value === frontEntryHost) return showToast('连接地址没有变化');
    await saveFrontEntryHost(value);
}

async function saveFrontEntryHost(value) {
    const res = await apiFetch('?api=edit_front_entry_host', {method: 'POST', body: JSON.stringify({front_entry_host: value})}).then(r => r.json());
    if(res.success) { frontEntryHost = res.front_entry_host; showToast(`${res.message}，复制配置会立即使用新地址`); loadData(); } else showToast(res.error, "error");
    return res;
}

async function updateBinding(tag, email) {
    try {
        const res = await requestJson('?api=update_binding', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({tag, email})
        });
        showToast(res.message || '路由调度已同步到 Xray');
    } catch (error) {
        showToast(error.message || '绑定更新失败，请重试', 'error');
    }
    try {
        await loadData();
    } catch (error) {
        showToast(error.message || '刷新绑定状态失败，请刷新页面', 'error');
    }
}

async function addNode(event) {
    event.preventDefault();
    if (addNodePending) return;
    const input = document.getElementById('vmessInput');
    const uri = input.value.trim();
    if(!uri) return showToast('请输入 vmess 链接', "error");
    const tag = vmessNodeTag(uri);
    const enableIx = document.getElementById('importEnableIx').checked;
    const button = event.currentTarget || document.getElementById('addNodeBtn');
    const originalHtml = button.innerHTML;
    addNodePending = true;
    button.disabled = true;
    button.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i>正在添加...';
    button.classList.add('opacity-60', 'cursor-wait');
    try {
        const res = await requestJson(`?api=add_node_from_uri&_=${Date.now()}`, {
            method: 'POST',
            headers: {
                'Accept': 'application/json',
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({uri, enable_ix: enableIx})
        });
        input.value = '';
        showToast(res.message || '节点添加成功');
        await loadData();
    } catch (error) {
        showToast(error.message || '节点添加失败，请重试', 'error');
    } finally {
        addNodePending = false;
        button.disabled = false;
        button.innerHTML = originalHtml;
        button.classList.remove('opacity-60', 'cursor-wait');
    }
}

async function deleteNode(event, tag) {
    event.preventDefault();
    event.stopPropagation();
    if(!confirm(`⚠️ 危险操作\n\n确定彻底删除 [ ${tag} ] 出口吗？相关 IX 线路、用户授权、自动池和端口规则引用会一起移除。`)) return;
    const button = event.currentTarget;
    const originalHtml = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i>';
    button.classList.add('opacity-60', 'cursor-wait');
    try {
        const res = await requestJson(`?api=delete_node&_=${Date.now()}`, {
            method: 'POST',
            headers: {
                'Accept': 'application/json',
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({tag})
        });
        showToast(res.message || `节点 ${tag} 已删除`);
        await loadData();
    } catch (error) {
        showToast(error.message || '删除失败，请重试', 'error');
    } finally {
        button.disabled = false;
        button.innerHTML = originalHtml;
        button.classList.remove('opacity-60', 'cursor-wait');
    }
}

async function restartService() {
    const btn = document.getElementById('rebootBtn');
    const originalHtml = btn.innerHTML;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i>处理中...';
    btn.disabled = true; btn.classList.add('opacity-70', 'cursor-wait');
    try {
        const res = await apiFetch('?api=restart_service', {method: 'POST'}).then(r => r.json());
        if(res.success) showToast(res.message); else showToast(res.error, "error");
    } catch (err) {
        showToast(err.message || "应用结果尚未确认，请查看任务状态", "error");
    } finally {
        setTimeout(() => { btn.innerHTML = originalHtml; btn.disabled = false; btn.classList.remove('opacity-70', 'cursor-wait'); }, 1500);
    }
}

async function testNodeIps() {
    const btn = document.getElementById('testIpBtn');
    const originalHtml = btn.innerHTML;
    btn.innerHTML = '<i class="fa-solid fa-satellite-dish fa-spin mr-2"></i>探测中...';
    btn.disabled = true; btn.classList.add('opacity-70', 'cursor-wait');
    try {
        const res = await apiFetch('?api=test_node_ips', {method: 'POST'}).then(r => r.json());
        if(res.success) { showToast(res.message); loadData(); } else showToast(res.error, "error");
    } catch (err) {
        showToast(err.message || '暂时无法确认任务结果，请刷新页面继续查看', "error");
    } finally {
        btn.innerHTML = originalHtml; btn.disabled = false; btn.classList.remove('opacity-70', 'cursor-wait');
    }
}

function showToast(msg, type="success") {
    const t = document.getElementById('toast');
    const icon = type === 'success' ? '<i class="fa-solid fa-circle-check text-xl"></i>' : (type === 'info' ? '<i class="fa-solid fa-spinner fa-spin text-xl"></i>' : '<i class="fa-solid fa-circle-xmark text-xl"></i>');
    const bgClass = type === 'success' ? 'bg-slate-800/95 border-emerald-500/50 text-white' : (type === 'info' ? 'bg-blue-600/95 border-blue-400 text-white shadow-blue-500/30' : 'bg-red-500/95 border-red-400 text-white shadow-red-500/30');
    t.innerHTML = `${icon} <span>${escapeHtml(msg)}</span>`;
    t.className = `fixed bottom-8 right-8 transform translate-y-0 opacity-100 transition-all duration-400 ease-out px-6 py-4 rounded-2xl shadow-2xl z-50 flex items-center gap-3 font-medium max-w-md pointer-events-none border backdrop-blur-xl ${bgClass}`;
    setTimeout(() => { t.classList.replace('translate-y-0', 'translate-y-12'); t.classList.replace('opacity-100', 'opacity-0'); }, 3500);
}

loadData().catch(error => showToast(error.message || '节点数据加载失败', 'error'));
