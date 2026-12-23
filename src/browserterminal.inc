<?php
namespace Engined\Rpc;

class BrowserTerminal extends \OMV\Rpc\ServiceAbstract
{
    public function getName()
    {
        return "BrowserTerminal";
    }

    public function initialize()
    {
        $this->registerMethod("getLaunch");
        $this->registerMethod("getNonce");
        $this->registerMethod("request");
    }

    public function getLaunch($params, $context)
    {
        $this->validateMethodContext($context, ["role" => OMV_ROLE_ADMINISTRATOR]);
        return '<p>Open a root shell on this server. Commands can change or delete system data.</p>'
             . '<p><a href="/omv-browser-terminal/index.html">Open Browser Terminal</a></p>';
    }

    public function request($params, $context)
    {
        $this->validateMethodContext($context, ["role" => OMV_ROLE_ADMINISTRATOR]);
        if (!is_array($params) || !isset($params["op"])) {
            throw new \InvalidArgumentException("Invalid request.");
        }
        $allowed = ["open", "poll", "input", "resize", "list",
                    "listSessions", "attach", "terminate",
                    "presetSave", "presetDelete", "historyClear"];
        if (!in_array($params["op"], $allowed, true)) {
            throw new \InvalidArgumentException("Unknown operation.");
        }
        if (!isset($params["nonce"]) || !is_string($params["nonce"])) {
            throw new \InvalidArgumentException("Missing request token. Reload the page.");
        }
        // The caller cannot choose the owner. The engine supplies the authenticated username.
        $params["owner"] = $context["username"];
        return $this->broker($params);
    }

    public function getNonce($params, $context)
    {
        $this->validateMethodContext($context, ["role" => OMV_ROLE_ADMINISTRATOR]);
        return $this->broker(["op" => "nonce", "owner" => $context["username"]]);
    }

    private function broker($params)
    {
        $message = json_encode($params, JSON_THROW_ON_ERROR);
        if (strlen($message) > 120000) {
            throw new \InvalidArgumentException("Request too large.");
        }
        $socket = @stream_socket_client(
            "unix:///run/omv-browser-terminal/control.sock", $errno, $error, 2
        );
        if (false === $socket) {
            throw new \RuntimeException("Terminal service is unavailable.");
        }
        stream_set_timeout($socket, 15);
        try {
            $message .= "\n";
            $offset = 0;
            while ($offset < strlen($message)) {
                $n = fwrite($socket, substr($message, $offset));
                if (false === $n || 0 === $n) {
                    throw new \RuntimeException("Failed to write to terminal service.");
                }
                $offset += $n;
            }
            $line = "";
            do {
                $part = fgets($socket, 8193);
                if (false === $part || strlen($line) + strlen($part) > 16777216) {
                    throw new \RuntimeException("Invalid terminal service response.");
                }
                $line .= $part;
            } while (!str_ends_with($part, "\n"));
            $reply = json_decode($line, true, 512, JSON_THROW_ON_ERROR);
            if (empty($reply["ok"])) {
                throw new \RuntimeException($reply["error"] ?? "Terminal service error.");
            }
            return $reply["result"];
        } finally {
            fclose($socket);
        }
    }
}
