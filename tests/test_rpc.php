<?php
// Run with PHP CLI. Stub the OMV role check and the private broker transport.
namespace OMV\Rpc {
    abstract class ServiceAbstract
    {
        public $methods = [];
        protected function registerMethod($name) { $this->methods[] = $name; }
        protected function validateMethodContext($context, $required)
        {
            if (!($context['role'] & $required['role'])) {
                throw new \RuntimeException("Forbidden");
            }
        }
    }
}
namespace Engined\Rpc {
    function stream_socket_client($uri, &$errno, &$err, $timeout) {
        if ($uri !== 'unix:///run/omv-browser-terminal/control.sock') {
            throw new \RuntimeException("Unexpected endpoint");
        }
        return fopen('php://memory', 'r+');
    }
    function stream_set_timeout($fd, $seconds) { return true; }
    function fwrite($fd, $text) {
        global $lastRequest;
        $lastRequest = json_decode($text, true, 512, JSON_THROW_ON_ERROR);
        $reply = json_encode(['ok'=>true, 'result'=>['payload'=>str_repeat('A', 20000)]]);
        \fwrite($fd, $reply . "\n");
        rewind($fd);
        return strlen($text);
    }
}
namespace {
    define('OMV_ROLE_ADMINISTRATOR', 1);
    require __DIR__.'/../src/browserterminal.inc';
    function check($ok) {
        if (!$ok) throw new RuntimeException('Failed RPC test');
    }
    function denied($callback) {
        try { $callback(); }
        catch (RuntimeException | InvalidArgumentException $e) { return; }
        throw new RuntimeException('Expected request to fail');
    }
    $service = new Engined\Rpc\BrowserTerminal();
    $service->initialize();
    $admin = ['username'=>'alice', 'role'=>1];
    $user = ['username'=>'bob', 'role'=>2];
    check($service->methods === ['getLaunch', 'getNonce', 'request']);
    foreach ($service->methods as $method) {
        denied(fn() => $service->$method(['op'=>'list', 'nonce'=>'test'], $user));
    }
    denied(fn() => $service->request(['op'=>'unregistered', 'nonce'=>'test'], $admin));
    denied(fn() => $service->request(['op'=>'input'], $admin));
    $service->getNonce([], $admin);
    check($lastRequest === ['op'=>'nonce','owner'=>'alice']);
    $result = $service->request(['op'=>'attach', 'nonce'=>'test', 'owner'=>'bob'], $admin);
    check($lastRequest['owner'] === 'alice');
    check(strlen($result['payload']) === 20000);
    echo "PHP ".PHP_VERSION." RPC checks passed\n";
}
