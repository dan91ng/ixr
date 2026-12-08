<?php
/**
 * IX 中转管理面板 Pro Max + (暗黑毛玻璃美化版 + 极简收纳交互版)
 * 增强：完美比例排版、UUID 大字号自适应、全局分离点击交互(复制与弹窗不冲突)
 */

session_start();

function h($value) {
    return htmlspecialchars((string)$value, ENT_QUOTES, 'UTF-8');
}

function normalizeFrontEntryHost($value) {
    $host = trim((string)$value);
    if (strpos($host, '://') !== false) {
        $parsedHost = parse_url($host, PHP_URL_HOST);
        if ($parsedHost) $host = $parsedHost;
    }
    $host = preg_replace('/[\/?#].*$/', '', $host);
    $host = trim($host, " \t\n\r\0\x0B[]");
    if (substr_count($host, ':') === 1 && preg_match('/^(.+):\d+$/', $host, $matches)) {
        $host = $matches[1];
    }
    return $host;
}

function loadFrontEntryHostSetting() {
    $stored = file_exists(FRONT_ENTRY_HOST_FILE) ? trim(file_get_contents(FRONT_ENTRY_HOST_FILE)) : '';
    $env = getenv('IX_PANEL_FRONT_ENTRY_HOST') ?: 'public.example.com';
    return normalizeFrontEntryHost($stored ?: $env ?: 'public.example.com');
}

function currentPublicBaseUrl() {
    $host = $_SERVER['HTTP_X_FORWARDED_HOST'] ?? $_SERVER['HTTP_HOST'] ?? '';
    $host = trim(explode(',', (string)$host)[0]);
    $host = preg_replace('/[^A-Za-z0-9._:-]/', '', $host);
    if ($host === '') return 'https://ix.example.com/';

    $proto = $_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '';
    $proto = strtolower(trim(explode(',', (string)$proto)[0]));
    if ($proto !== 'https' && $proto !== 'http') {
        $proto = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') ? 'https' : 'http';
    }
    return $proto . '://' . $host . '/';
}

// ================= 配置区 =================
define('FRONT_ENTRY_HOST_FILE', getenv('IXR_ADMIN_FRONT_HOST') ?: '/var/lib/' . 'v2' . 'ray-panel/front_entry_host');
define('FRONT_ENTRY_HOST', loadFrontEntryHostSetting());
define('SUB_PUBLIC_BASE_URL', rtrim(getenv('IX_PANEL_PUBLIC_BASE_URL') ?: currentPublicBaseUrl(), '/') . '/');
define('ADMIN_SUB_SECRET_FILE', getenv('IXR_ADMIN_SUB_SECRET') ?: '/var/lib/' . 'v2' . 'ray-panel/admin_sub_secret');
require_once __DIR__ . '/lib/user_store.php';
require_once __DIR__ . '/lib/ix_admin_xray.php';
require_once __DIR__ . '/lib/assets.php';
// ==========================================

// --- IXR integrated authentication ---
if (isset($_GET['sub'])) {
    session_write_close();
    outputAdminSubscription();
}
if (isset($_GET['action']) && $_GET['action'] === 'logout') {
    session_destroy(); header("Location: /admin.php"); exit;
}
$adminFallbackPassword = (string)(getenv('IXR_ADMIN_PASSWORD') ?: 'change-me');
$adminSessionValid = false;
try {
    $adminSessionValid = ixr_admin_session_valid($adminFallbackPassword);
} catch (Throwable $error) {
    $adminSessionValid = false;
}
if (!$adminSessionValid) {
    $_SESSION = [];
    session_destroy();
    if (isset($_GET['api'])) {
        header('Content-Type: application/json');
        http_response_code(401);
        echo json_encode(['success' => false, 'error' => 'Not logged in']);
        exit;
    }
    header('Location: /admin.php');
    exit;
}
$_SESSION['logged_in'] = true;
$adminCsrf = ixr_csrf_token();
session_write_close();
header('Cache-Control: no-store, no-cache, must-revalidate, max-age=0');
header('Pragma: no-cache');
if (isset($_GET['api'])) {
    ixr_admin_xray_handle_api();
}

function getAdminSubscriptionSecret() {
    if (file_exists(ADMIN_SUB_SECRET_FILE)) return trim(file_get_contents(ADMIN_SUB_SECRET_FILE));
    $secret = bin2hex(random_bytes(32));
    file_put_contents(ADMIN_SUB_SECRET_FILE, $secret);
    @chmod(ADMIN_SUB_SECRET_FILE, 0600);
    return $secret;
}

function currentAdminSubscriptionToken() {
    return substr(hash_hmac('sha256', 'admin-' . date('Ym'), getAdminSubscriptionSecret()), 0, 32);
}

function buildVmessLink($node, $inboundPort) {
    if (empty($node['frontend_uuid'])) return '';
    $config = [
        'v' => '2',
        'ps' => 'HKIX|' . ($node['tag'] ?? '') . '-' . ($node['config_ip'] ?? ''),
        'add' => FRONT_ENTRY_HOST,
        'port' => (string)$inboundPort,
        'id' => $node['frontend_uuid'],
        'aid' => '0',
        'scy' => 'auto',
        'net' => 'tcp',
        'type' => 'none',
        'host' => '',
        'path' => '',
        'tls' => '',
        'sni' => '',
        'alpn' => '',
        'fp' => '',
        'insecure' => '0'
    ];
    return 'vmess://' . base64_encode(json_encode($config, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT));
}

function buildSurgeProxyLine($node, $inboundPort) {
    if (empty($node['frontend_uuid'])) return '';
    $name = 'HKIX|' . ($node['tag'] ?? '') . '-' . ($node['config_ip'] ?? '');
    $name = preg_replace('/[\r\n,=]+/', '-', $name);
    return sprintf(
        '%s = vmess, %s, %d, username=%s, vmess-aead=true',
        $name,
        FRONT_ENTRY_HOST,
        (int)$inboundPort,
        $node['frontend_uuid']
    );
}

function outputAdminSubscription() {
    $token = $_GET['sub'] ?? '';
    if (!hash_equals(currentAdminSubscriptionToken(), $token)) {
        http_response_code(403);
        header('Content-Type: text/plain; charset=utf-8');
        echo 'invalid token';
        exit;
    }
    $format = strtolower(trim($_GET['format'] ?? 'v2ray'));
    if (!in_array($format, ['v2ray', 'surge'], true)) {
        http_response_code(400);
        header('Content-Type: text/plain; charset=utf-8');
        echo 'unsupported subscription format';
        exit;
    }
    if ($format === 'surge') {
        $data = ixr_admin_xray_panel_data(false);
        $lines = [];
        foreach ($data['nodes'] as $node) {
            $line = buildSurgeProxyLine($node, $data['inbound_port']);
            if ($line) $lines[] = $line;
        }
        header('Content-Type: text/plain; charset=utf-8');
        header('Content-Disposition: inline; filename=hkix-surge.conf');
        echo implode(chr(10), $lines);
        exit;
    }
    $data = ixr_admin_xray_panel_data(false);
    $links = [];
    foreach ($data['nodes'] as $node) {
        $link = buildVmessLink($node, $data['inbound_port']);
        if ($link) $links[] = $link;
    }
    header('Content-Type: text/plain; charset=utf-8');
    echo base64_encode(implode("\n", $links));
    exit;
}

function buildPanelData(): array
{
    return ixr_admin_xray_panel_data();
}


?>
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8"><title>统一出口管理 | 线路管理</title>
    <link rel="stylesheet" href="<?=h(ixr_asset_url('ix-admin-tailwind.css'))?>">
    <link rel="stylesheet" href="<?=h(ixr_asset_url('ix-admin-icons.css'))?>">
    <link rel="stylesheet" href="<?=h(ixr_asset_url('ix-admin-custom.css'))?>">
</head>
<body class="text-slate-800 antialiased selection:bg-indigo-100 selection:text-indigo-900 pb-16 relative ix-admin-integrated" data-embedded="<?=isset($_GET['embedded']) ? '1' : '0'?>">

    <nav class="glass-nav">
        <div class="ix-hero-inner">
            <div>
                <h1 class="ix-hero-title"><i class="fa-solid fa-diagram-project"></i>统一出口管理</h1>
                <div class="ix-port-row">
                    <button type="button" id="inboundPortBtn" onclick="editInboundPort()" class="ix-port-pill" title="点击修改主监听端口">
                        <i class="fa-solid fa-satellite-dish"></i><span>监听端口</span><b id="inboundPort">---</b>
                    </button>
                    <button type="button" id="frontEntryHostBtn" onclick="editFrontEntryHost()" class="ix-port-pill" title="点击修改导出 VMess 的连接地址">
                        <i class="fa-solid fa-globe"></i><span>连接地址</span><b id="frontEntryHost">---</b>
                    </button>
                </div>
            </div>
            <div class="ix-toolbar">
                <button id="testIpBtn" onclick="testNodeIps()" class="ix-action" title="穿透测速"><i class="fa-solid fa-network-wired"></i><span class="ix-action-label">穿透测速</span></button>
                <button id="rebootBtn" onclick="restartService()" class="ix-action primary" title="重新应用 Xray"><i class="fa-solid fa-rotate"></i><span class="ix-action-label">应用 Xray</span></button>
                <button onclick="copySubscriptionUrl()" class="ix-action" title="复制订阅"><i class="fa-solid fa-rss"></i><span class="ix-action-label">订阅</span></button>
                <a href="<?=h(getenv('IX_PANEL_GRAFANA_URL') ?: '#')?>" target="_blank" rel="noopener noreferrer" class="ix-action" title="Grafana 监控"><i class="fa-solid fa-chart-line"></i><span class="ix-action-label">监控</span></a>
                <?php if (!isset($_GET['embedded'])): ?>
                    <a href="/admin.php?section=account" class="ix-action" title="修改密码"><i class="fa-solid fa-key"></i><span class="ix-action-label">修改密码</span></a>
                    <a href="?action=logout" class="ix-action danger" title="退出登录"><i class="fa-solid fa-power-off"></i><span class="ix-action-label">退出登录</span></a>
                <?php endif; ?>
            </div>
        </div>
    </nav>

    <div class="ix-admin-summary">
        <div class="ix-admin-metric"><i class="fa-solid fa-server"></i><div><span>全部出口</span><b id="ixNodeCount">--</b></div></div>
        <div class="ix-admin-metric"><i class="fa-solid fa-route"></i><div><span>IX 线路</span><b id="ixRouteCount">--</b></div></div>
        <div class="ix-admin-metric"><i class="fa-solid fa-shuffle"></i><div><span>IXR 专用</span><b id="ixrOnlyCount">--</b></div></div>
        <div class="ix-admin-metric"><i class="fa-solid fa-users"></i><div><span>前端用户</span><b id="ixClientCount">--</b></div></div>
        <div class="ix-admin-metric"><i class="fa-solid fa-satellite-dish"></i><div><span>监听端口</span><b id="ixInboundMetric">--</b></div></div>
    </div>

    <!-- 主容器 -->
    <div class="ix-admin-layout max-w-[1500px] mx-auto mt-8 px-4 grid grid-cols-1 xl:grid-cols-12 gap-8">

        <!-- 左侧：节点与路由区 (比例 7) -->
        <div class="xl:col-span-7 space-y-6">

            <div class="ix-card bg-white p-6 rounded-2xl min-h-[154px] flex flex-col justify-between shadow-sm border border-slate-200 hover:shadow-md transition-shadow">
                <div class="flex items-center justify-between gap-3 mb-5">
                    <h3 class="font-bold text-slate-800 text-lg flex items-center"><i class="fa-solid fa-link mr-2 text-indigo-500 bg-indigo-50 p-2 rounded-lg"></i>新增出口节点</h3>
                    <button type="button" onclick="openCreateNodeModal()" class="text-sm font-bold text-indigo-600 bg-indigo-50 hover:bg-indigo-100 border border-indigo-100 px-4 py-2 rounded-xl transition"><i class="fa-solid fa-sliders mr-2"></i>手动新增</button>
                </div>
                <div class="flex gap-3 relative">
                    <div class="absolute inset-y-0 left-0 pl-4 flex items-center pointer-events-none"><i class="fa-solid fa-paste text-slate-400"></i></div>
                    <input type="text" id="vmessInput" placeholder="在此粘贴 vmess:// 链接..." class="flex-1 bg-slate-50 border border-slate-200 rounded-xl pl-11 pr-4 py-3 focus:bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition-all text-sm shadow-inner">
                    <button id="addNodeBtn" type="button" onclick="addNode(event)" class="bg-slate-800 text-white px-8 py-3 rounded-xl hover:bg-slate-700 transition shadow-md font-medium whitespace-nowrap flex items-center">
                        <i class="fa-solid fa-plus mr-2"></i>添加
                    </button>
                </div>
                <label class="mt-4 flex items-center gap-3 text-sm font-bold text-slate-700 cursor-pointer w-fit">
                    <input type="checkbox" id="importEnableIx" checked class="w-4 h-4 accent-indigo-600">
                    <span>同时加入 IX 线路并生成前端连接</span>
                </label>
            </div>

            <div class="ix-card bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden hover:shadow-md transition-shadow flex flex-col">
                <div class="p-5 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
                    <h3 class="font-bold text-slate-800 text-lg flex items-center"><i class="fa-solid fa-server mr-2 text-blue-500 bg-blue-50 p-2 rounded-lg"></i>全部出口节点</h3>
                    <span class="text-xs font-medium text-slate-500 bg-white border px-3 py-1 rounded-full shadow-sm">点击名称编辑完整配置 | IX 线路可绑定前端用户</span>
                </div>
                <div class="overflow-x-auto custom-scrollbar">
                    <table class="w-full text-left border-collapse">
                        <thead class="table-header text-slate-500 text-xs font-bold uppercase tracking-wider sticky top-0 z-10">
                            <tr>
                                <th class="px-5 py-4 border-b border-slate-200">出口名称 / 类型 / UUID</th>
                                <th class="px-5 py-4 border-b border-slate-200">落地地址 / 探测出口</th>
                                <th class="px-5 py-4 border-b border-slate-200 min-w-[220px]">IX 线路设置</th>
                                <th class="px-5 py-4 border-b border-slate-200 text-center">操作</th>
                            </tr>
                        </thead>
                        <tbody id="nodeTable" class="divide-y divide-slate-100 text-sm"></tbody>
                    </table>
                </div>
            </div>
        </div>

        <!-- 右侧：入站用户区 (比例 5) -->
        <div class="xl:col-span-5 flex flex-col gap-6">
            <div class="ix-card bg-white p-6 rounded-2xl shadow-sm border border-slate-200 hover:shadow-md transition-shadow">
                <div class="ix-export-settings">
                    <div class="ix-export-field">
                        <h3 class="font-bold text-slate-800 text-lg flex items-center mb-4"><i class="fa-solid fa-globe mr-2 text-emerald-500 bg-emerald-50 p-2 rounded-lg"></i>导出连接地址</h3>
                        <input type="text" id="frontEntryHostInput" placeholder="填写前置转发域名或 IP" class="ix-export-input w-full bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 focus:bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition-all text-sm shadow-inner">
                        <button type="button" onclick="saveFrontEntryHostFromInput()" class="ix-export-save bg-indigo-600 text-white px-5 py-3 rounded-xl hover:bg-indigo-700 transition shadow-md font-bold"><i class="fa-solid fa-floppy-disk mr-2"></i>保存地址</button>
                    </div>
                    <div class="ix-export-field">
                        <h3 class="font-bold text-slate-800 text-lg flex items-center mb-4"><i class="fa-solid fa-satellite-dish mr-2 text-indigo-500 bg-indigo-50 p-2 rounded-lg"></i>监听端口</h3>
                        <input type="number" id="sharedInboundPortInput" min="1" max="65535" step="1" placeholder="1–65535" aria-label="Xray 共享监听端口" class="ix-export-input w-full bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 focus:bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition-all text-sm shadow-inner">
                        <button type="button" id="saveSharedInboundPortBtn" onclick="saveSharedInboundPort()" class="ix-export-save bg-indigo-600 text-white px-5 py-3 rounded-xl hover:bg-indigo-700 transition shadow-md font-bold"><i class="fa-solid fa-floppy-disk mr-2"></i>保存端口</button>
                    </div>
                </div>
                <p class="text-xs text-slate-500 mt-4">监听端口用于 Xray 共享入站，不影响 Web；保存后请同步调整防火墙及前置转发。</p>
            </div>

            <div class="ix-card bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden hover:shadow-md transition-shadow flex flex-col h-full">
                <div class="p-5 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
                    <h3 class="font-bold text-slate-800 text-lg flex items-center"><i class="fa-solid fa-users mr-2 text-purple-500 bg-purple-50 p-2 rounded-lg"></i>前端用户配置</h3>
                    <span class="text-xs font-medium text-slate-500 bg-white border px-3 py-1 rounded-full shadow-sm">点击整行编辑前端连接UUID | 点击UUID复制</span>
                </div>
                <div class="overflow-x-auto custom-scrollbar flex-1">
                    <table class="w-full text-left border-collapse">
                        <thead class="table-header text-slate-500 text-xs font-bold uppercase tracking-wider sticky top-0 z-10">
                            <tr>
                                <th class="px-5 py-4 border-b border-slate-200">前端用户标识 (Email)</th>
                                <th class="px-5 py-4 border-b border-slate-200">前端连接UUID</th>
                            </tr>
                        </thead>
                        <tbody id="clientTable" class="divide-y divide-slate-100"></tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>

    <div id="nodeModal" class="fixed inset-0 bg-slate-900/60 backdrop-blur-sm hidden items-start justify-center z-50 transition-opacity opacity-0 overflow-y-auto px-4 py-6">
        <div id="nodeModalCard" class="bg-white rounded-3xl shadow-2xl w-full max-w-5xl p-7 transform scale-95 transition-all duration-300 my-auto">
            <div class="flex justify-between items-start gap-5 mb-6">
                <div>
                    <div class="flex items-center gap-3"><h3 id="modalModeTitle" class="text-xl font-bold text-slate-800">编辑出口节点</h3><span id="modalNodeType" class="node-type-badge ixr">IXR 专用</span></div>
                    <p class="text-sm text-slate-500 mt-2">统一维护出口地址、探测端口、VMess 传输参数和 IX 线路属性。</p>
                </div>
                <button type="button" onclick="closeNodeModal()" class="text-slate-400 hover:text-slate-600 p-2"><i class="fa-solid fa-xmark text-xl"></i></button>
            </div>
            <input type="hidden" id="modalOldTag">
            <div class="space-y-6">
                <section class="bg-slate-50/80 border border-slate-200 rounded-2xl p-5">
                    <h4 class="font-bold text-slate-800 mb-4 flex items-center"><i class="fa-solid fa-server text-indigo-500 mr-2"></i>基础配置</h4>
                    <div class="grid grid-cols-1 md:grid-cols-2 gap-x-4 gap-y-3">
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">出口名称</label><input type="text" id="modalTag" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm font-bold text-slate-800 focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">本地探测端口</label><input type="number" id="modalProbePort" placeholder="新增时留空自动分配" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm font-mono text-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">服务器地址</label><input type="text" id="modalAddress" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm font-mono text-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">远端端口</label><input type="number" id="modalPort" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm font-mono text-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div class="md:col-span-2"><label class="block text-xs font-bold text-slate-500 mb-1.5">用户 ID / UUID</label><input type="text" id="modalUuid" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-[13px] font-mono text-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                    </div>
                </section>
                <section class="bg-slate-50/80 border border-slate-200 rounded-2xl p-5">
                    <h4 class="font-bold text-slate-800 mb-4 flex items-center"><i class="fa-solid fa-sliders text-blue-500 mr-2"></i>VMess 与传输配置</h4>
                    <div class="grid grid-cols-1 md:grid-cols-3 gap-x-4 gap-y-3">
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">AlterID</label><input type="number" id="modalAid" value="0" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">Security</label><input type="text" id="modalSecurity" value="auto" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">Network</label><select id="modalNetwork" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"><option value="tcp">tcp</option><option value="ws">ws</option><option value="grpc">grpc</option></select></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">伪装 Type</label><input type="text" id="modalHeaderType" value="none" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">TLS</label><select id="modalTls" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"><option value="">关闭</option><option value="tls">tls</option></select></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">允许不安全</label><select id="modalInsecure" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"><option value="0">否</option><option value="1">是</option></select></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">Host</label><input type="text" id="modalHost" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">Path / ServiceName</label><input type="text" id="modalPath" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">SNI</label><input type="text" id="modalSni" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">ALPN</label><input type="text" id="modalAlpn" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                        <div><label class="block text-xs font-bold text-slate-500 mb-1.5">Fingerprint</label><input type="text" id="modalFp" class="w-full bg-white border border-slate-200 rounded-xl px-4 py-3 text-sm focus:ring-2 focus:ring-indigo-500 outline-none"></div>
                    </div>
                </section>
                <section class="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <label class="flex items-center justify-between bg-indigo-50 border border-indigo-100 rounded-2xl px-5 py-4 cursor-pointer hover:bg-indigo-100/70 transition"><span><b class="block text-slate-800">启用 IX 线路</b><small class="text-slate-500">生成共享入口线路，可供用户授权及前端连接使用</small></span><input type="checkbox" id="modalEnableIx" onchange="syncNodeTypeControls()" class="w-5 h-5 accent-indigo-600"></label>
                    <label id="modalShowOnFrontWrap" class="flex items-center justify-between bg-purple-50 border border-purple-100 rounded-2xl px-5 py-4 cursor-pointer hover:bg-purple-100/70 transition"><span><b class="block text-slate-800">前台显示</b><small class="text-slate-500">控制管理员 IX 订阅是否显示该线路</small></span><input type="checkbox" id="modalShowOnFront" class="w-5 h-5 accent-purple-600"></label>
                </section>
            </div>
            <div class="mt-7 flex justify-end gap-3">
                <button type="button" onclick="closeNodeModal()" class="px-5 py-3 rounded-xl font-bold text-slate-600 bg-slate-100 hover:bg-slate-200 transition">取消</button>
                <button id="modalSaveButton" type="button" onclick="saveNodeModal()" class="px-7 py-3 rounded-xl bg-indigo-600 text-white font-bold hover:bg-indigo-700 transition shadow-lg shadow-indigo-500/30">保存并应用</button>
            </div>
        </div>
    </div>

    <!-- 弹窗：编辑前端用户 UUID -->
    <div id="clientModal" class="fixed inset-0 bg-slate-900/60 backdrop-blur-sm hidden items-center justify-center z-50 transition-opacity opacity-0">
        <div id="clientModalCard" class="bg-white rounded-3xl shadow-2xl w-[420px] p-7 transform scale-95 transition-all duration-300">
            <div class="flex justify-between items-center mb-6">
                <h3 class="text-xl font-bold text-slate-800">配置前端用户</h3>
                <button onclick="closeClientModal()" class="text-slate-400 hover:text-slate-600"><i class="fa-solid fa-xmark text-xl"></i></button>
            </div>
            <div class="mb-4 text-center">
                <span class="inline-block bg-purple-50 text-purple-700 border border-purple-100 font-bold px-4 py-1.5 rounded-full text-sm" id="modalClientEmailDisplay"></span>
            </div>
            <input type="hidden" id="modalClientEmail">
            <div class="space-y-4">
                <div>
                    <label class="block text-xs font-bold text-slate-500 uppercase tracking-wider mb-1.5 text-center">前端连接 UUID (清空则重新生成)</label>
                    <input type="text" id="modalClientUuid" class="w-full text-center bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 text-[13px] font-mono text-slate-600 focus:bg-white focus:ring-2 focus:ring-purple-500 outline-none transition">
                </div>
            </div>
            <div class="mt-8">
                <button onclick="saveClientModal()" class="w-full bg-purple-600 text-white font-bold py-3.5 rounded-xl hover:bg-purple-700 transition shadow-lg shadow-purple-500/30">确认保存</button>
            </div>
        </div>
    </div>

    <!-- 弹窗：修改后台密码 -->
    <div id="passwordModal" class="fixed inset-0 bg-slate-900/60 backdrop-blur-sm hidden items-center justify-center z-50 transition-opacity opacity-0">
        <div id="passwordModalCard" class="bg-white rounded-3xl shadow-2xl w-[420px] p-7 transform scale-95 transition-all duration-300">
            <div class="flex justify-between items-center mb-6">
                <h3 class="text-xl font-bold text-slate-800">修改后台密码</h3>
                <button onclick="closePasswordModal()" class="text-slate-400 hover:text-slate-600"><i class="fa-solid fa-xmark text-xl"></i></button>
            </div>
            <div class="space-y-4">
                <input type="password" id="currentPass" placeholder="当前密码" class="w-full bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 text-sm text-slate-800 focus:bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition">
                <input type="password" id="newPass" placeholder="新密码，至少 6 位" class="w-full bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 text-sm text-slate-800 focus:bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition">
                <input type="password" id="confirmPass" placeholder="确认新密码" class="w-full bg-slate-50 border border-slate-200 rounded-xl px-4 py-3 text-sm text-slate-800 focus:bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition">
            </div>
            <div class="mt-8">
                <button onclick="savePasswordModal()" class="w-full bg-slate-800 text-white font-bold py-3.5 rounded-xl hover:bg-slate-700 transition shadow-lg shadow-slate-500/20">确认修改</button>
            </div>
        </div>
    </div>

    <div id="toast" class="fixed bottom-6 right-6 transform translate-y-24 opacity-0 transition-all duration-300 ease-out px-6 py-4 rounded-xl shadow-2xl z-50 flex items-center gap-3 text-white font-medium max-w-md pointer-events-none border border-white/10 backdrop-blur-md"></div>

    <div id='subscriptionModal' onclick='if(event.target===this) closeSubscriptionModal()' class='fixed inset-0 bg-slate-900/60 backdrop-blur-sm hidden items-center justify-center z-[60] transition-opacity opacity-0 px-4'>
        <div id='subscriptionModalCard' class='bg-white rounded-3xl shadow-2xl w-full max-w-[460px] p-7 transform scale-95 transition-all duration-300'>
            <div class='flex justify-between items-start gap-4 mb-6'>
                <div class='flex items-center gap-3'>
                    <div class='w-11 h-11 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center'><i class='fa-solid fa-rss text-lg'></i></div>
                    <div><h3 class='text-xl font-bold text-slate-800'>选择订阅格式</h3></div>
                </div>
                <button onclick='closeSubscriptionModal()' class='text-slate-400 hover:text-slate-600 p-1'><i class='fa-solid fa-xmark text-xl'></i></button>
            </div>
            <div class='space-y-3'>
                <button onclick='copyVmessSubscription()' class='w-full text-left border border-slate-200 hover:border-indigo-300 hover:bg-indigo-50/60 rounded-2xl p-4 transition-all group flex items-center gap-4'>
                    <span class='w-11 h-11 rounded-xl bg-indigo-100 text-indigo-600 flex items-center justify-center group-hover:bg-indigo-600 group-hover:text-white transition-colors'><i class='fa-solid fa-link'></i></span>
                    <span class='flex-1'><span class='block font-bold text-slate-800'>VMess 订阅链接</span><span class='block text-xs text-slate-500 mt-1'>适用于 v2rayN、v2rayNG、Shadowrocket 等客户端</span></span>
                    <i class='fa-solid fa-chevron-right text-slate-300 group-hover:text-indigo-500'></i>
                </button>
                <button onclick='copySurgeSubscription()' class='w-full text-left border border-slate-200 hover:border-purple-300 hover:bg-purple-50/60 rounded-2xl p-4 transition-all group flex items-center gap-4'>
                    <span class='w-11 h-11 rounded-xl bg-purple-100 text-purple-600 flex items-center justify-center group-hover:bg-purple-600 group-hover:text-white transition-colors'><i class='fa-solid fa-wave-square'></i></span>
                    <span class='flex-1'><span class='block font-bold text-slate-800'>Surge 订阅链接</span><span class='block text-xs text-slate-500 mt-1'>Surge 外部策略列表格式，可用于 policy-path</span></span>
                    <i class='fa-solid fa-chevron-right text-slate-300 group-hover:text-purple-500'></i>
                </button>
            </div>
        </div>
    </div>

    <div id="taskStatus" class="hidden fixed top-4 left-1/2 -translate-x-1/2 z-40 w-11/12 max-w-xl p-3 rounded-xl shadow-lg border border-blue-200 bg-blue-50 text-blue-700" role="status" aria-live="polite"><span class="task-text"></span><button type="button" class="float-right ml-3" aria-label="关闭任务提示" onclick="this.parentElement.classList.add('hidden')">×</button></div>
    <script id="ixr-config" type="application/json"><?=json_encode(['frontEntryHost' => FRONT_ENTRY_HOST, 'subscriptionUrl' => SUB_PUBLIC_BASE_URL . 'ix-admin.php?sub=' . currentAdminSubscriptionToken(), 'csrf' => $adminCsrf], JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT | JSON_UNESCAPED_SLASHES)?></script>
    <script src="<?=h(ixr_asset_url('ix-admin-tasks.js'))?>" defer></script>
    <script src="<?=h(ixr_asset_url('ix-admin.js'))?>" defer></script>
</body>
</html>
