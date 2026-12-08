<?php
// Exercise the actual POST handler with isolated sessions and data. Replace
// shell_exec only, so no system service or network command runs in the test.
if (function_exists('shell_exec')) {
    fwrite(STDERR, "This test requires -d disable_functions=shell_exec\n");
    exit(2);
} else {
    function shell_exec($command) {
        if (str_starts_with($command, '/usr/local/bin/ixr-apply-async ')) {
            file_put_contents(getenv('IXR_DATA').'/scheduled.log', $command."\n", FILE_APPEND);
        }
        return '';
    }
}
if (!function_exists('file_get_contents')) {
    function file_get_contents($filename) {
        if (str_replace('\\', '/', $filename) === str_replace('\\', '/', getenv('IXR_TEST_UNREADABLE'))) {
            trigger_error('Permission denied: '.$filename, E_USER_WARNING);
            return false;
        }
        $handle = fopen($filename, 'rb');
        if ($handle === false) return false;
        try { return stream_get_contents($handle); }
        finally { fclose($handle); }
    }
}
ini_set('session.save_path', getenv('IXR_DATA'));
session_id(bin2hex(random_bytes(16)));
session_start();
require_once dirname($argv[2]).'/lib/user_store.php';
ixr_mark_admin_session('change-me');
session_write_close();
$_POST = json_decode(file_get_contents($argv[1]), true);
$_GET = [];
$_SERVER['REQUEST_METHOD'] = 'POST';
register_shutdown_function(function () {
    echo json_encode(['flash' => $_SESSION['ixr_flash'] ?? null, 'error' => error_get_last()], JSON_UNESCAPED_UNICODE);
});
file_put_contents($argv[1].'.started', 'ready');
require $argv[2];
