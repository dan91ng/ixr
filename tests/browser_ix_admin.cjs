// Run with: node tests/browser_ix_admin.cjs
// Requires Playwright and its Chromium browser in the development environment.
// All HTTP responses are intercepted; no PHP server or live service is used.
module.exports = async function run(page, scripts) {
    const assert = {
        equal(actual, expected) {
            if (actual !== expected) throw new Error(`Expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
        },
        deepEqual(actual, expected) {
            this.equal(JSON.stringify(actual), JSON.stringify(expected));
        },
    };
    if (!scripts) {
        const fs = require('node:fs');
        const path = require('node:path');
        scripts = Object.fromEntries(['ix-admin-tasks.js', 'ix-admin.js'].map(name =>
            [name, fs.readFileSync(path.join(__dirname, '../src/ixr-manager/public/assets', name), 'utf8')]));
    }
    const client = email => ({email, id: '00000000-0000-4000-8000-000000000001'});
    const node = tag => ({tag, uuid: 'test-uuid', config_ip: '192.0.2.10', config_port: 443,
        probe_port: 19010, latency: '待探测', exit_ip: '待探测', network: 'tcp', is_ix_route: true});
    const payload = {success: true, inbound_port: 10183, front_entry_host: 'old.example.test',
        clients: [client('A'), client('B')], nodes: [node('Node-A'), node('Untouched')],
        bindings: {'Node-A': 'A'}, refreshing: false};
    let completed = false, submitted = null, polls = 0;
    const taskId = 'config-' + 'a'.repeat(32);
    const html = `<!doctype html><html><head><meta charset="utf-8">
        <script id="ixr-config" type="application/json">${JSON.stringify({csrf: 'test-csrf',
            frontEntryHost: payload.front_entry_host, subscriptionUrl: '/subscription'})}</script>
        <script src="/assets/ix-admin-tasks.js" defer></script>
        <script src="/assets/ix-admin.js" defer></script></head><body>
        <span id="inboundPort"></span><span id="frontEntryHost"></span>
        <input id="frontEntryHostInput"><input id="sharedInboundPortInput">
        <div id="taskStatus" class="hidden"><span class="task-text"></span></div><div id="toast"></div>
        <table><tbody id="nodeTable"></tbody></table><table><tbody id="clientTable"></tbody></table>
        </body></html>`;
    const handler = async route => {
        const request = route.request();
        const url = new URL(request.url());
        const script = scripts[url.pathname.split('/').pop()];
        if (script) return route.fulfill({contentType: 'text/javascript; charset=utf-8', body: script});
        const api = url.searchParams.get('api');
        if (api === 'get_data') return route.fulfill({json: payload});
        if (api === 'edit_front_entry_host') {
            submitted = {csrf: request.headers()['x-csrf-token'], body: request.postDataJSON()};
            return route.fulfill({status: 202, json: {success: true, accepted: true, task_id: taskId}});
        }
        if (api === 'task_status') {
            polls += 1;
            return route.fulfill({json: {success: true, task: {id: taskId,
                status: completed ? 'succeeded' : 'queued', phase: completed ? 'applied' : 'queued',
                result: completed ? {success: true, message: '连接地址已更新', front_entry_host: payload.front_entry_host} : null}}});
        }
        return route.fulfill({contentType: 'text/html', body: html});
    };
    await page.route('http://ixr.test/**', handler);
    try {
        await page.goto('http://ixr.test/ix-admin.php');
        await page.waitForFunction(() => document.querySelectorAll('#nodeTable tr').length === 2);
        assert.deepEqual(await page.locator('#nodeTable select').evaluateAll(items => items.map(item => item.options.length)), [2, 1]);
        await page.locator('#nodeTable tr[data-key="Node-A"] select').focus();
        await page.evaluate(() => {
            window.originalRow = document.querySelector('#nodeTable tr[data-key="Node-A"]');
            originalRow.querySelector('select').value = 'B'; // Rejected/unsaved edit.
        });

        payload.clients.push(client('C'));
        payload.nodes.push(node('Node-C'));
        payload.bindings['Node-C'] = 'C';
        await page.evaluate(() => loadData());
        const state = () => page.evaluate(() => {
            const row = document.querySelector('#nodeTable tr[data-key="Node-A"]');
            const select = row.querySelector('select');
            return {sameRow: row === originalRow, value: select.value,
                options: [...select.options].map(option => option.value),
                untouchedCount: document.querySelector('#nodeTable tr[data-key="Untouched"] select').options.length,
                newCount: document.querySelector('#nodeTable tr[data-key="Node-C"] select').options.length};
        });
        assert.deepEqual(await state(), {sameRow: true, value: 'A', options: ['', 'A', 'B', 'C'], untouchedCount: 1, newCount: 2});

        payload.clients = [client('A'), client('C')];
        await page.evaluate(() => { originalRow.querySelector('select').value = 'C'; });
        await page.evaluate(() => loadData());
        assert.deepEqual(await state(), {sameRow: true, value: 'A', options: ['', 'A', 'C'], untouchedCount: 1, newCount: 2});
        await page.evaluate(() => {
            window.originalOption = originalRow.querySelector('option');
            originalRow.querySelector('select').value = 'C';
        });
        await page.evaluate(() => loadData());
        assert.equal(await page.evaluate(() => originalRow.querySelector('option') === originalOption), true);
        assert.equal((await state()).value, 'A');
        await page.locator('#nodeTable tr[data-key="Untouched"] select').focus();
        assert.deepEqual(await page.locator('#nodeTable tr[data-key="Untouched"] select').evaluate(select => [...select.options].map(item => item.value)), ['', 'A', 'C']);

        await page.evaluate(() => { window.saveResult = saveFrontEntryHost('new.example.test'); });
        await page.waitForFunction(() => document.querySelector('.task-text').textContent.includes('等待后台处理'));
        assert.equal(polls > 0, true);
        assert.deepEqual(submitted, {csrf: 'test-csrf', body: {front_entry_host: 'new.example.test'}});
        assert.equal(await page.locator('#frontEntryHost').textContent(), 'old.example.test');
        payload.front_entry_host = 'new.example.test';
        completed = true;
        const result = await page.evaluate(() => saveResult);
        assert.equal(result.front_entry_host, 'new.example.test');
        await page.waitForFunction(() => document.getElementById('frontEntryHost').textContent === 'new.example.test');
        assert.deepEqual(await page.evaluate(() => savedTaskIds()), []);
        return {bindingCatalog: 'passed', queuedFrontHost: 'passed'};
    } finally {
        await page.unroute('http://ixr.test/**', handler);
    }
};

if (typeof require !== 'undefined' && require.main === module) {
    (async () => {
        const {chromium} = require('playwright');
        const browser = await chromium.launch({headless: true});
        try {
            console.log(JSON.stringify(await module.exports(await browser.newPage())));
        } finally {
            await browser.close();
        }
    })().catch(error => { console.error(error); process.exitCode = 1; });
}
