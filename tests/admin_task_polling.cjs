// Run with: node --test tests/admin_task_polling.cjs
// Real production scripts with isolated DOM/fetch and a deterministic clock.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');
const scripts = ['ix-admin-tasks.js', 'ix-admin.js'].map(name =>
    fs.readFileSync(path.join(__dirname, '../src/ixr-manager/public/assets', name), 'utf8'));
const taskId = 'probe-' + 'b'.repeat(32);
const result = {success: true, message: '新的出口 IP 探测完毕'};

function response(status, body) {
    return {ok: status >= 200 && status < 300, status,
        json: async () => body, clone: () => response(status, body)};
}

function harness(statusResponse) {
    let now = 0, nextId = 0, calls = 0, aborted = 0;
    const timers = new Map(), storage = new Map();
    const classList = {add() {}, remove() {}, replace() {}};
    const elements = {
        'ixr-config': {textContent: JSON.stringify({csrf: 'test-csrf', subscriptionUrl: '/sub'})},
        testIpBtn: {innerHTML: '穿透测速', disabled: false, classList},
        taskStatus: {classList, querySelector: () => elements.message},
        message: {textContent: ''}, toast: {innerHTML: '', classList},
    };
    const never = signal => new Promise((_resolve, reject) => {
        if (signal) signal.addEventListener('abort', () => {
            aborted += 1;
            reject(new DOMException('Timed out', 'AbortError'));
        }, {once: true});
    });
    const context = vm.createContext({
        Headers, Response, AbortController, DOMException, console,
        document: {getElementById: id => elements[id]},
        window: {addEventListener() {}},
        sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
        setTimeout: (callback, milliseconds) => {
            const id = ++nextId;
            timers.set(id, {at: now + milliseconds, callback});
            return id;
        },
        clearTimeout: id => timers.delete(id),
        fetch: async (url, options = {}) => {
            if (url.includes('api=task_status')) {
                calls += 1;
                return statusResponse({call: calls, signal: options.signal, never});
            }
            if (url.includes('api=test_node_ips')) {
                assert.equal(options.headers.get('X-CSRF-Token'), 'test-csrf');
                return response(202, {success: true, accepted: true, task_id: taskId});
            }
            // Initial and post-probe list loads are independent of this test.
            return new Promise(() => {});
        },
    });
    for (const script of scripts) vm.runInContext(script, context);
    return {
        elements,
        get calls() { return calls; },
        get aborted() { return aborted; },
        get elapsed() { return now; },
        saved: () => JSON.parse(storage.get('ixr-admin-tasks') || '[]'),
        async run() {
            let settled = false, failure;
            vm.runInContext('testNodeIps()', context).then(() => { settled = true; }, error => {
                failure = error; settled = true;
            });
            for (let step = 0; step < 3000 && !settled; step += 1) {
                // Drain fetch/JSON/promise jobs before advancing fake time.
                await new Promise(setImmediate);
                if (settled) break;
                const first = [...timers.entries()].sort((a, b) => a[1].at - b[1].at)[0];
                assert.ok(first, 'Waiting forever without a request deadline');
                const [id, timer] = first;
                timers.delete(id);
                now = timer.at;
                timer.callback();
            }
            assert.ok(settled, 'Polling did not finish within its retry budget');
            if (failure) throw failure;
            assert.equal(elements.testIpBtn.disabled, false);
            assert.equal(elements.testIpBtn.innerHTML, '穿透测速');
        },
    };
}

test('JSON 503 retries and clears the task only after actual success', async () => {
    const app = harness(({call}) => call === 1
        ? response(503, {success: false, error: 'temporarily unavailable'})
        : response(200, {success: true, task: {status: 'succeeded', phase: 'applied', result}}));
    await app.run();
    assert.equal(app.calls, 2);
    assert.deepEqual(app.saved(), []);
    assert.match(app.elements.toast.innerHTML, /新的出口 IP 探测完毕/);
});

test('a hanging status request times out and a later poll can succeed', async () => {
    const app = harness(({call, signal, never}) => call === 1 ? never(signal)
        : response(200, {success: true, task: {status: 'succeeded', phase: 'applied', result}}));
    await app.run();
    assert.equal(app.aborted, 1);
    assert.equal(app.calls, 2);
    assert.deepEqual(app.saved(), []);
    assert.equal(app.elapsed, 12000);
});

test('repeated hanging requests exhaust the budget and keep the task resumable', async () => {
    const app = harness(({signal, never}) => never(signal));
    await app.run();
    assert.equal(app.aborted, 31);
    assert.equal(app.calls, 31);
    assert.equal(app.elapsed, 370000);
    assert.deepEqual(app.saved(), [taskId]);
    assert.match(app.elements.toast.innerHTML, /刷新页面继续查看/);
});

test('a hanging JSON response body is also covered by the deadline', async () => {
    const app = harness(({call, signal, never}) => call === 1
        ? {...response(200, {}), json: () => never(signal)}
        : response(200, {success: true, task: {status: 'succeeded', phase: 'applied', result}}));
    await app.run();
    assert.equal(app.aborted, 1);
    assert.equal(app.calls, 2);
    assert.deepEqual(app.saved(), []);
});

test('network failures, malformed JSON and gateway errors share the retry budget', async () => {
    const app = harness(({call}) => {
        if (call === 1) throw new TypeError('connection lost');
        if (call === 2) return {...response(200, {}), json: async () => { throw new SyntaxError('invalid JSON'); }};
        if (call === 3) return response(502, {success: false});
        if (call === 4) return response(504, {success: false});
        return response(200, {success: true, task: {status: 'succeeded', phase: 'applied', result}});
    });
    await app.run();
    assert.equal(app.calls, 5);
    assert.deepEqual(app.saved(), []);
});

for (const status of ['failed', 'interrupted']) {
    test(`known ${status} task displays its actual error without retrying`, async () => {
        const app = harness(() => response(200, {success: true,
            task: {status, phase: 'rolled_back', error: '真实应用错误'}}));
        await app.run();
        assert.equal(app.calls, 1);
        assert.deepEqual(app.saved(), []);
        assert.match(app.elements.toast.innerHTML, /真实应用错误/);
    });
}

test('a definitive HTTP error stops waiting while preserving the unresolved task', async () => {
    const app = harness(() => response(403, {success: false, error: '请重新登录'}));
    await app.run();
    assert.equal(app.calls, 1);
    assert.deepEqual(app.saved(), [taskId]);
    assert.match(app.elements.toast.innerHTML, /请重新登录/);
});
