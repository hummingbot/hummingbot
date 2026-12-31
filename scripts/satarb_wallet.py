# SPDX-License-Identifier: Apache-2.0
"""One-use local EIP-1193 approval page. No remote scripts or stored credentials."""

import json
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

PAGE = """<!doctype html><meta charset="utf-8"><title>SATARB</title>
<h1>SATARB · One Base report</h1>
<p>Confirm the recipient independently. Check the wallet displays exactly 0.02 USDC.</p>
<pre id="details"></pre><button id="approve">Review in wallet</button>
<p id="status"></p>
<script nonce="NONCE">
const typed = TYPED;
document.querySelector('#details').textContent = JSON.stringify(typed.message, null, 2);
async function approve(provider, data, active = async () => true) {
  if (!provider) throw Error('Install an EIP-1193 browser wallet.');
  const accounts = await provider.request({method:'eth_requestAccounts'});
  if (accounts[0].toLowerCase() !== data.message.from ||
      await provider.request({method:'eth_chainId'}) !== '0x2105')
    throw Error('Select the configured customer account and Base network.');
  if (!(await active())) throw Error('Approval stopped.');
  return provider.request({method:'eth_signTypedData_v4',params:[accounts[0],JSON.stringify(data)]});
}
document.querySelector('#approve').onclick = async function () {
  this.disabled = true;
  const status = document.querySelector('#status');
  try {
    const signature = await approve(window.ethereum, typed, async () => {
      const response = await fetch(location.pathname, {method:'HEAD', cache:'no-store'});
      return response.ok;
    });
    const result = await fetch(location.pathname,{method:'POST',body:signature});
    status.textContent = result.ok ? 'Returned to SATARB. Close this tab.' : 'Approval expired.';
  } catch {status.textContent='Approval failed. Check account and Base network. Do not pay again.';}
};
</script>"""


def approve(typed, stop_event=None):
    def stopped():
        return stop_event is not None and stop_event.is_set()

    if stopped():
        raise InterruptedError('Wallet approval stopped')
    token = secrets.token_urlsafe(32)
    path = "/" + token
    result = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            if stopped() or self.path != path or self.headers.get("Host") != host:
                return self.send_error(403)
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_GET(self):
            if stopped() or self.path != path or self.headers.get("Host") != host:
                return self.send_error(403)
            page = PAGE.replace("NONCE", token).replace(
                "TYPED", json.dumps(typed).replace("<", r"\u003c")
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src 'nonce-{token}'; connect-src 'self'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(page.encode())

        def do_POST(self):
            if (
                stopped()
                or self.path != path
                or self.headers.get("Host") != host
                or self.headers.get("Origin") != origin
                or self.headers.get("Content-Length") != "132"
            ):
                return self.send_error(403)
            candidate = self.rfile.read(132).decode('ascii')
            if stopped():
                return self.send_error(403)
            result.append(candidate)
            self.send_response(204)
            self.end_headers()

        def setup(self):
            super().setup()
            self.connection.settimeout(3)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        origin = "http://" + host
        deadline = min(time.time() + 120, int(typed["message"]["validBefore"]) - 3)
        server.timeout = 0.2
        if stopped():
            raise InterruptedError('Wallet approval stopped')
        if not webbrowser.open(origin + path):
            raise RuntimeError("Local desktop browser required")
        while not stopped() and not result and time.time() < deadline:
            server.handle_request()
        if stopped():
            raise InterruptedError('Wallet approval stopped')
        if not result or time.time() >= deadline:
            raise TimeoutError("Wallet approval expired")
        return result[0]
