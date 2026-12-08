<?php
declare(strict_types=1);

function ixr_admin_xray_call(string $action, array $input = []): array
{
    $command = ['sudo', '-n', '/usr/local/bin/ixr-admin-xray'];
    $descriptors = [
        0 => ['pipe', 'r'],
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];
    $process = proc_open($command, $descriptors, $pipes, null, ['PATH' => '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin']);
    if (!is_resource($process)) {
        throw new RuntimeException('无法启动 IXR Xray 管理后端');
    }

    fwrite($pipes[0], json_encode(['action' => $action, 'input' => $input], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
    fclose($pipes[0]);
    $stdout = stream_get_contents($pipes[1]);
    fclose($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[2]);
    $code = proc_close($process);

    $decoded = json_decode(trim((string)$stdout), true);
    if (!is_array($decoded)) {
        $message = trim((string)$stderr);
        throw new RuntimeException($message !== '' ? $message : 'IXR Xray 管理后端返回无效结果');
    }
    if ($code !== 0 && !isset($decoded['error'])) {
        $decoded['success'] = false;
        $decoded['error'] = 'IXR Xray 管理后端执行失败';
    }
    return $decoded;
}

function ixr_admin_xray_panel_data(bool $includeProbes = true): array
{
    $result = ixr_admin_xray_call($includeProbes ? 'get_data' : 'get_subscription_data');
    if (($result['success'] ?? false) !== true) {
        throw new RuntimeException((string)($result['error'] ?? '无法读取 Xray 线路数据'));
    }
    return $result;
}

function ixr_admin_xray_handle_api(): never
{
    header('Content-Type: application/json; charset=utf-8');
    $input = json_decode((string)file_get_contents('php://input'), true);
    if (!is_array($input)) {
        $input = [];
    }
    try {
        $action = (string)($_GET['api'] ?? '');
        $mutations = ['edit_node', 'create_node', 'update_binding', 'add_node_from_uri',
            'edit_client_uuid', 'delete_node', 'edit_inbound_port', 'edit_front_entry_host', 'restart_service', 'test_node_ips'];
        if (in_array($action, $mutations, true)) {
            if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' ||
                !ixr_verify_csrf((string)($_SERVER['HTTP_X_CSRF_TOKEN'] ?? ''))) {
                http_response_code(403);
                echo json_encode(['success' => false, 'error' => '页面已过期，请刷新后重试']);
                exit;
            }
        }
        // The privileged submission endpoint is only exposed via this allowlist.
        if ($action === 'submit_task' || $action === 'refresh_probes') {
            throw new RuntimeException('不支持的管理操作');
        }
        if (in_array($action, $mutations, true)) {
            // Task payloads are JSON objects, including bodyless POST requests.
            $result = ixr_admin_xray_call('submit_task', ['operation' => $action, 'payload' => (object)$input]);
            http_response_code(202);
        } else {
            if ($action === 'task_status') $input['task_id'] = (string)($_GET['task_id'] ?? $input['task_id'] ?? '');
            $result = ixr_admin_xray_call($action, $input);
        }
        if (($result['success'] ?? false) !== true) {
            http_response_code(400);
        }
        echo json_encode($result, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    } catch (Throwable $error) {
        http_response_code(500);
        echo json_encode(['success' => false, 'error' => $error->getMessage()], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    }
    exit;
}
