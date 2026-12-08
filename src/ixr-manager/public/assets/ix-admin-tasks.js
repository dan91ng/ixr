// Submissions return HTTP 202. Only the independent task result means success.
const taskLabels = {
    queued: '已受理，等待后台处理', saving: '正在保存配置', applying: '配置已保存，正在应用',
    recovering: '应用失败，正在恢复', rolled_back: '失败，已恢复本次修改',
    recovery_failed: '自动恢复失败，请检查服务状态', applied: '已完成',
};
let probeRefreshTask = '';
const TASK_STATUS_TIMEOUT_MS = 10000;
const TASK_STATUS_MAX_FAILURES = 30;

function taskMessage(message) {
    const target = document.getElementById('taskStatus');
    if (!target) return;
    target.classList.remove('hidden');
    target.querySelector('.task-text').textContent = message;
}

async function requestTaskStatus(taskId) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), TASK_STATUS_TIMEOUT_MS);
    try {
        const response = await fetch('?api=task_status&task_id=' + encodeURIComponent(taskId), {
            cache: 'no-store', credentials: 'same-origin', signal: controller.signal,
        });
        // Keep the deadline active while reading/parsing the response body.
        const payload = await response.json();
        return {response, payload};
    } finally {
        clearTimeout(timeout);
    }
}

async function pollTask(taskId) {
    let failures = 0;
    for (let attempt = 0; attempt < 900; attempt += 1) {
        let response, payload;
        try {
            ({response, payload} = await requestTaskStatus(taskId));
            if ([408, 425, 429].includes(response.status) || response.status >= 500) {
                throw new Error('任务状态服务暂时不可用');
            }
            if (!payload || (response.ok && payload.success && !payload.task?.status)) {
                throw new Error('任务状态响应格式错误');
            }
        } catch (error) {
            failures += 1;
            taskMessage('任务仍在后台执行，正在重新连接…');
            if (failures > TASK_STATUS_MAX_FAILURES) throw new Error('暂时无法获取任务结果，后台任务可继续执行，请刷新页面继续查看');
            await new Promise(resolve => setTimeout(resolve, 2000));
            continue;
        }
        if (!response.ok || !payload.success) throw new Error(payload.error || '读取任务失败');
        failures = 0;
        const task = payload.task;
        taskMessage(taskLabels[task.phase] || '正在后台处理');
        if (task.status === 'succeeded') {
            taskMessage(task.result.message || '配置已生效');
            return task.result;
        }
        if (task.status === 'failed' || task.status === 'interrupted') {
            const message = (taskLabels[task.phase] || '任务失败') + '：' + task.error;
            taskMessage(message);
            return {success: false, error: message};
        }
        await new Promise(resolve => setTimeout(resolve, 1000));
    }
    throw new Error('任务仍在后台执行，请刷新页面继续查看');
}

function savedTaskIds() {
    try { return JSON.parse(sessionStorage.getItem('ixr-admin-tasks') || '[]'); }
    catch (error) { return []; }
}

function rememberTask(taskId, remove = false) {
    try {
        const ids = new Set(savedTaskIds());
        if (remove) ids.delete(taskId); else ids.add(taskId);
        sessionStorage.setItem('ixr-admin-tasks', JSON.stringify([...ids]));
    } catch (error) { /* Private browsing may disable storage. */ }
}

async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (String(options.method || 'GET').toUpperCase() === 'POST') headers.set('X-CSRF-Token', IXR_CONFIG.csrf);
    const response = await fetch(url, {...options, headers, cache: 'no-store', credentials: 'same-origin'});
    const accepted = await response.clone().json().catch(() => null);
    if (!accepted || !accepted.accepted || !accepted.task_id) return response;
    rememberTask(accepted.task_id);
    taskMessage('已受理，正在后台处理');
    const result = await pollTask(accepted.task_id);
    rememberTask(accepted.task_id, true);
    return new Response(JSON.stringify(result), {status: result.success ? 200 : 400, headers: {'Content-Type': 'application/json'}});
}

function populateBindingOptions(select, current = select.value) {
    if (select.dataset.populated === '1' && select.dataset.catalogVersion === String(bindingCatalogVersion)) return;
    const fragment = document.createDocumentFragment();
    fragment.append(new Option('-- 未绑定 (阻断连接) --', ''));
    for (const client of clientsCache) fragment.append(new Option(client.email, client.email));
    select.replaceChildren(fragment);
    select.value = current;
    select.dataset.populated = '1';
    select.dataset.catalogVersion = String(bindingCatalogVersion);
}

function patchRows(table, htmlRows, emptyMessage) {
    const old = new Map([...table.rows].map(row => [row.dataset.key, row]));
    if (!htmlRows.length) {
        table.innerHTML = '<tr><td colspan="4" class="px-5 py-12 text-center text-slate-400"></td></tr>';
        table.rows[0].cells[0].textContent = emptyMessage;
        return;
    }
    for (const html of htmlRows) {
        const template = document.createElement('template');
        template.innerHTML = '<table><tbody>' + html + '</tbody></table>';
        const row = template.content.querySelector('tr');
        const previous = old.get(row.dataset.key);
        if (previous && previous.dataset.rendered === html) {
            // A rejected binding edit may have changed the live select while
            // its saved row HTML stayed identical. Restore the saved value.
            const savedSelect = row.querySelector('select');
            const previousSelect = previous.querySelector('select');
            if (savedSelect && previousSelect) {
                // Refresh only selectors already expanded, keeping other rows lazy.
                if (previousSelect.dataset.populated === '1') populateBindingOptions(previousSelect, savedSelect.value);
                previousSelect.value = savedSelect.value;
            }
            table.append(previous);
            old.delete(row.dataset.key);
        } else {
            row.dataset.rendered = html;
            if (previous) { previous.replaceWith(row); old.delete(row.dataset.key); }
            table.append(row);
        }
    }
    for (const row of old.values()) row.remove();
}

async function scheduleProbeRefresh(taskId) {
    if (probeRefreshTask === taskId) return;
    probeRefreshTask = taskId;
    try {
        for (let attempt = 0; attempt < 120; attempt += 1) {
            await new Promise(resolve => setTimeout(resolve, 1000));
            const {response, payload: result} = await requestTaskStatus(taskId);
            if (!response.ok || !result.success) break;
            if (['succeeded', 'failed', 'interrupted'].includes(result.task.status)) {
                if (result.task.status === 'succeeded') await loadData();
                break;
            }
        }
    } catch (error) { /* Keep displaying the last snapshot on network failure. */ }
    finally { if (probeRefreshTask === taskId) probeRefreshTask = ''; }
}

window.addEventListener('DOMContentLoaded', async () => {
    for (const taskId of savedTaskIds()) {
        try {
            const result = await pollTask(taskId);
            rememberTask(taskId, true);
            showToast(result.message || result.error, result.success ? 'success' : 'error');
            await loadData();
        } catch (error) { taskMessage(error.message); }
    }
});
