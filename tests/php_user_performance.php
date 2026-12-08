<?php
// Isolated CLI integration harness; no service commands or network I/O.
if (function_exists('shell_exec')) {
    fwrite(STDERR, "Run with -d disable_functions=shell_exec\n");
    exit(2);
} else {
    function shell_exec($command) { return ''; }
}
if (!function_exists('file_get_contents')) {
    function file_get_contents($filename) {
        // PHP CLI does not populate php://input. Use stdin for the API body,
        // keeping parsing and task serialization in the production handler.
        if ($filename === 'php://input') return stream_get_contents(STDIN);
        $handle = fopen($filename, 'rb');
        if ($handle === false) return false;
        try { return stream_get_contents($handle); }
        finally { fclose($handle); }
    }
}
ini_set('session.save_path', getenv('IXR_TEST_DATA'));
session_id(bin2hex(random_bytes(16)));
session_start();
require_once $argv[1] . '/lib/user_store.php';
ixr_mark_admin_session('change-me');
$csrf = ixr_csrf_token();
session_write_close();
if ($argv[2] === 'ix-api') {
    // Exercise the real HTTP handler with a privileged-helper test double.
    function proc_open($command, $descriptors, &$pipes, $cwd = null, $env = null) {
        $response = fopen('php://temp', 'r+');
        fwrite($response, json_encode(['success' => true, 'accepted' => true,
            'task_id' => 'config-' . str_repeat('a', 32)]));
        rewind($response);
        $pipes = [fopen(getenv('IXR_TEST_DATA') . '/helper-request.json', 'w'),
            $response, fopen('php://temp', 'r+')];
        return fopen('php://temp', 'r+');
    }
    function proc_close($process) { fclose($process); return 0; }
    $request = json_decode($argv[3], true);
    $_GET['api'] = $request['api'];
    $_SERVER['REQUEST_METHOD'] = 'POST';
    $_SERVER['HTTP_X_CSRF_TOKEN'] = empty($request['invalid_csrf']) ? $csrf : 'invalid';
    ob_start();
    register_shutdown_function(function () {
        $body = json_decode(ob_get_clean(), true);
        $path = getenv('IXR_TEST_DATA') . '/helper-request.json';
        echo json_encode(['status' => http_response_code(), 'body' => $body,
            'request' => is_file($path) ? json_decode(file_get_contents($path), true) : null]);
    });
    require_once $argv[1] . '/lib/ix_admin_xray.php';
    ixr_admin_xray_handle_api();
}
$_SERVER['REQUEST_METHOD'] = $argv[2] === 'post' ? 'POST' : 'GET';
$_SERVER['HTTP_HOST'] = 'localhost';
$_GET = $argv[2] === 'page' ? json_decode($argv[3], true) : [];
$_POST = $argv[2] === 'post' ? json_decode($argv[3], true) + ['csrf' => $csrf] : [];
if ($argv[2] === 'post') $_SERVER['HTTP_X_REQUESTED_WITH'] = 'fetch';
if ($argv[2] === 'ix-page') { require $argv[1] . '/ix-admin.php'; exit; }
if ($argv[2] !== 'list') { require $argv[1] . '/users-admin.php'; exit; }
class CountingPDO extends PDO {
    public int $queries = 0;
    public function prepare(string $query, array $options = []): PDOStatement|false {
        $this->queries++;
        return parent::prepare($query, $options);
    }
    public function query(string $query, ?int $fetchMode = null, mixed ...$args): PDOStatement|false {
        $this->queries++;
        return $fetchMode === null ? parent::query($query) : parent::query($query, $fetchMode, ...$args);
    }
}
$database = new CountingPDO('sqlite:' . getenv('IXR_USERS_DB'), null, null, [
    PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]);
$started = microtime(true);
$users = ixr_list_users($database, 50);
echo json_encode(['queries' => $database->queries, 'count' => count($users),
    'seconds' => microtime(true) - $started, 'first' => $users[0] ?? null], JSON_UNESCAPED_UNICODE);
