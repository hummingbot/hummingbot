# SPDX-License-Identifier: Apache-2.0
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from eth_utils import to_checksum_address

from scripts.satarb_payment import MERCHANT
from scripts.satarb_report import SATARBReportConfig, post, run_once
from scripts.satarb_wallet import PAGE


class Wallet(unittest.TestCase):
    def test_default_no_request(self):
        self.assertEqual(to_checksum_address(MERCHANT), MERCHANT)
        with patch("scripts.satarb_report.purchase") as purchase:
            self.assertIsNone(run_once(SATARBReportConfig()))
            purchase.assert_not_called()

    def test_payment_transport(self):
        response = MagicMock()
        response.getcode.return_value = 402
        with patch("scripts.satarb_report.urllib.request.build_opener") as build:
            opener = build.return_value
            opener.open.return_value = response
            post(b"{}", "customer-01", None)
            post(b"{}", "customer-01", "synthetic")
            first, second = [call.args[0] for call in opener.open.call_args_list]
            self.assertEqual(
                first.full_url, "https://satarb.globalbtc.workers.dev/v1/report"
            )
            self.assertEqual(first.full_url, second.full_url)
            self.assertEqual(first.data, second.data)
            self.assertIsNone(first.get_header("Payment-signature"))
            self.assertEqual(second.get_header("Payment-signature"), "synthetic")
            self.assertEqual(second.get_header("Idempotency-key"), "customer-01")

    def test_browser_provider(self):
        js = PAGE[
            PAGE.index("async function approve") : PAGE.index(
                "document.querySelector('#approve')"
            )
        ]
        subprocess.run(
            [
                "node",
                "-e",
                js
                + """
const assert = require('node:assert/strict');
const data = {message:{from:'0xabc'}};
async function test(){
  let chain='0x1', account='0xABC', prompts=0;
  const provider = {request:async ({method,params})=>{
    if(method==='eth_requestAccounts')return [account];
    if(method==='eth_chainId')return chain;
    assert.equal(method,'eth_signTypedData_v4');
    assert.deepEqual(params,[account,JSON.stringify(data)]);
    prompts++;
    return 'synthetic';
  }};
  await assert.rejects(approve(provider,data));
  chain='0x2105'; account='0xDEF';
  await assert.rejects(approve(provider,data));
  account='0xABC';
  assert.equal(await approve(provider,data),'synthetic');
  assert.equal(prompts,1);
}
test().catch(e=>{console.error(e);process.exitCode=1});
""",
            ],
            check=True,
            timeout=10,
        )
