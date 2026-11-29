"""Run: python -m unittest tests.integration.test_web_application -v."""

import json
import io
import tempfile
import threading
import unittest
from html import escape
from contextlib import redirect_stderr
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from xrpl.wallet import Wallet
from xrpl.core.binarycodec import encode

from src.pistis.application.common import Context, drops, proposal_id
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.ledger import Ledger, LedgerError
from src.pistis.infrastructure.storage.json_store import JsonStore
from src.pistis.infrastructure.audit import capture_result, capture_transaction, operation_log
from src.pistis.web import api
from src.pistis.web.app import DIAGRAMS_DIR, PistisHandler, render_page
from src.pistis.web.routes import PAGES
from src.pistis.web.routes.flow import DIAGRAMS


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        # A camada off-chain (N05) é opt-in; estes testes cobrem o comportamento padrão,
        # mesmo que PISTIS_OFFCHAIN=1 esteja no ambiente (revisão N05, ponto 6).
        env = patch.dict("os.environ", {"PISTIS_OFFCHAIN": ""})
        env.start()
        self.addCleanup(env.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wallets = {role: Wallet.create() for role in (
            "loan_broker", "borrower", "depositor", "credential_issuer", "genesis",
        )}
        self.rules = self.root / "rules.json"
        JsonStore(self.rules).write({role: {"issuers": [{
            "address": self.wallets["credential_issuer"].address,
            "credentialTypes": ["DepositorType" if role == "depositor" else "BorrowerType"],
        }]} for role in ("depositor", "borrower")})
        self.ledger = Mock()
        self.ledger.send.side_effect = self.result_for
        self.ledger.sign_transaction.side_effect = lambda tx, wallet: {"Account": wallet.address, **tx}
        self.ledger.sign_counterparty.side_effect = lambda tx, wallet, prefix: dict(tx)
        self.ledger.submit.side_effect = self.result_for
        self.ledger.rpc.side_effect = self.rpc_result
        self.credentials = []
        self.nodes = {}
        self.ctx = Context(self.ledger, JsonStore(self.root / "state.json"),
                           JsonStore(self.root / "pending.json"), self.rules,
                           log_root=self.root / "application")
        self.ctx.wallet = lambda role: self.wallets[role]
        self.count = 0

    def result_for(self, tx, *args):
        self.count += 1
        types = {"PermissionedDomainSet": "PermissionedDomain", "VaultCreate": "Vault",
                 "LoanBrokerSet": "LoanBroker", "LoanSet": "Loan"}
        nodes = []
        if tx["TransactionType"] in types:
            object_id = f"{self.count:064X}"
            nodes.append({"CreatedNode": {
                "LedgerIndex": object_id, "LedgerEntryType": types[tx["TransactionType"]],
            }})
            self.nodes[object_id] = {"LedgerEntryType": types[tx["TransactionType"]], **tx}
            if tx["TransactionType"] == "VaultCreate":
                self.nodes[object_id]["ShareMPTID"] = "9" * 48
                self.nodes["9" * 48] = {"DomainID": tx["DomainID"]}
        if tx["TransactionType"] == "CredentialCreate":
            self.credentials.append({"index": f"{self.count:064X}", "Subject": tx["Subject"],
                                     "Issuer": args[0].address, "CredentialType": tx["CredentialType"], "Flags": 0,
                                     **({"Expiration": tx["Expiration"]} if "Expiration" in tx else {})})
        if tx["TransactionType"] == "CredentialAccept":
            for credential in self.credentials:
                if credential["Subject"] == args[0].address and credential["Issuer"] == tx["Issuer"] and credential["CredentialType"] == tx["CredentialType"]:
                    credential["Flags"] = 0x10000
        return {"hash": "A" * 64, "meta": {"TransactionResult": "tesSUCCESS", "AffectedNodes": nodes}}

    def rpc_result(self, method, **params):
        if method == "ledger":
            return {"ledger_hash": "F" * 64, "ledger": {"close_time": 100}}
        if method == "account_objects":
            return {"account_objects": [c for c in self.credentials if params["account"] in (c["Subject"], c["Issuer"])]}
        if method == "ledger_entry":
            return {"node": self.nodes[params.get("index") or params["mpt_issuance"]]}
        if method == "account_info":
            return {"account_data": {"Sequence": 1}}
        raise AssertionError(method)

    def execute(self, role, op, **values):
        if op in ("create_depositor_domain", "create_borrower_domain") and "selected_credentials" not in values:
            policy_role = "depositor" if op == "create_depositor_domain" else "borrower"
            values["selected_credentials"] = json.dumps([{"issuer": i, "credential_type": t} for i, t in self.ctx.pairs(policy_role)])
        return api.execute(role, op, values, self.ctx)

    def issue_for(self, role):
        request = self.execute(role, "request_credential")["request"]
        return self.execute("credential-issuer", "issue_credential", request_id=request["id"])

    def configure(self):
        for op in ("create_depositor_domain", "create_borrower_domain", "create_private_vault", "set_loan_broker", "deposit_cover"):
            self.execute("loan-broker", op)

    def test_happy_path_keeps_liquidity(self):
        for role in api.ROLE_NAMES:
            self.execute(role, "fund_account")
        self.configure()
        for role in ("depositor", "borrower"):
            self.issue_for(role)
            self.execute(role, "accept_credential")
        self.execute("depositor", "deposit", amount="1000")
        proposal = self.execute("loan-broker", "prepare_loan")["proposal"]
        pending = self.ctx.proposals.read()[0]["transaction"]
        self.assertEqual(pending["PrincipalRequested"], "100000000")
        self.assertIn("BorrowerDomainID", next(c.args[0] for c in self.ledger.send.call_args_list
                                             if c.args[0]["TransactionType"] == "VaultCreate"))
        with self.assertRaises(ValueError):
            self.execute("loan-broker", "deposit_cover")
        self.execute("borrower", "sign_submit_loan", proposal_id=proposal["id"], proposal_fingerprint=proposal["fingerprint"])
        self.assertFalse(self.execute("borrower", "list_proposals")["proposals"])
        self.execute("borrower", "consult_loan")
        self.execute("borrower", "pay_loan", amount="100")
        self.execute("borrower", "consult_loan")
        self.execute("borrower", "delete_loan")
        self.assertNotIn("loan_id", self.ctx.state.read())
        self.assertIn("vault_id", self.ctx.state.read())
        self.assertFalse(any(c.args[0]["TransactionType"] == "VaultWithdraw" for c in self.ledger.send.call_args_list))

    def test_stale_proposal_cannot_be_signed(self):
        self.configure()
        self.execute("loan-broker", "prepare_loan")
        with self.assertRaises(ValueError):
            self.execute("borrower", "sign_submit_loan", proposal_id="old")
        self.ledger.submit.assert_not_called()
        self.assertTrue(self.ctx.proposals.read())

    def test_failed_transaction_preserves_state(self):
        self.execute("loan-broker", "create_depositor_domain")
        before = self.ctx.state.read()
        self.ledger.send.side_effect = LedgerError("tecNO_PERMISSION")
        with self.assertRaises(LedgerError):
            self.execute("loan-broker", "create_borrower_domain")
        self.assertEqual(before, self.ctx.state.read())

    def test_default_credentials_follow_rules(self):
        for role in ("depositor", "borrower"):
            self.issue_for(role)
            tx = self.ledger.send.call_args.args[0]
            self.execute(role, "accept_credential")
            self.assertEqual(tx["CredentialType"], self.ledger.send.call_args.args[0]["CredentialType"])
            self.assertEqual(tx["Subject"], self.wallets[role].address)
        self.execute("credential-issuer", "revoke_credential", subject_role="borrower")
        self.assertEqual(self.ledger.send.call_args.args[0]["TransactionType"], "CredentialDelete")

    def test_public_context_has_no_keys_or_signatures(self):
        self.configure()
        self.execute("loan-broker", "prepare_loan")
        records = self.ctx.proposals.read()
        tx = records[0]["transaction"]
        tx.update(TxnSignature="PRIVATE_SENTINEL", SigningPubKey="HIDDEN_SENTINEL")
        self.ctx.proposals.write(records)
        data = self.execute("borrower", "list_proposals")
        encoded = json.dumps(data)
        self.assertNotIn("PRIVATE_SENTINEL", encoded)
        self.assertNotIn("HIDDEN_SENTINEL", encoded)
        for wallet in self.wallets.values():
            self.assertNotIn(wallet.seed, encoded)
            self.assertNotIn(wallet.private_key, encoded)

    def test_rendered_actions_are_allowlisted(self):
        for slug, page in PAGES.items():
            self.assertIn("<html", render_page(slug))
            if "steps" in page:
                for operation in page["steps"]:
                    for name, _ in operation["buttons"]:
                        self.assertIn(name, api.OPERATIONS[slug])
        with self.assertRaises(ValueError):
            self.execute("borrower", "create_private_vault")

    def test_amount_validation(self):
        self.assertEqual(drops("1.000001"), "1000001")
        for invalid in ("NaN", "Infinity", "-1", "0", "0.0000001"):
            with self.assertRaises(ValueError):
                drops(invalid)

    def test_flow_page_uses_the_documented_diagrams(self):
        home = render_page("")
        self.assertIn('class="role-card journey" href="/poc-pistis/flow"', home)
        self.assertNotIn("Do credenciamento ao pagamento", home)
        html = render_page("flow")
        self.assertEqual(html.count('class="panel flow-part"'), 3)
        self.assertEqual(html.count('<pre class="mermaid">'), 3)
        self.assertIn("/static/vendor/mermaid.min.js", html)
        self.assertIn("/static/flow.js", html)
        self.assertNotIn("Código Mermaid", html)
        self.assertNotIn('<form ', html)
        for title, filename in DIAGRAMS:
            self.assertIn(title, html)
            self.assertIn(escape((DIAGRAMS_DIR / filename).read_text(encoding="utf-8")), html)

    def test_documentation_renders_root_readme(self):
        html = render_page("documentation")
        self.assertIn('href="/poc-pistis/documentation" aria-current="page">Documentação</a>', html)
        self.assertLess(html.index('>Emissor de Credenciais</a>'), html.index('>Documentação</a>'))
        self.assertIn('<article class="panel documentation"', html)
        self.assertIn("PoC Pistis", html)
        self.assertIn("<table>", html)
        self.assertIn("<pre>", html)
        self.assertIn('id="-estrutura-do-projeto"', html)
        self.assertIn('/poc-pistis/flow#flow-part-1', html)
        home = render_page("")
        self.assertEqual(home.count('class="role-card"'), 4)

    def test_theme_control_is_available_on_every_page(self):
        for slug in PAGES:
            html = render_page(slug)
            self.assertIn('id="theme-toggle"', html)
            self.assertIn('aria-label="Alternar modo escuro"', html)
            self.assertLess(html.index('/static/theme.js'), html.index('/static/style.css'))
            self.assertIn('/static/theme.css', html)

    def test_issuer_uses_optional_local_datetime_picker(self):
        html = render_page("credential-issuer")
        self.assertIn('type="datetime-local"', html)
        self.assertIn('Data e hora de expiração (fuso local, opcional)', html)
        self.assertNotIn('segundos desde 01/01/2000', html)

    def test_origination_uses_one_duration_field_for_both_roles(self):
        for role in ("loan-broker", "borrower"):
            html = render_page(role)
            self.assertEqual(html.count('name="payment_interval"'), 1)
            self.assertIn('placeholder="DD:HH:MM"', html)
            self.assertIn('value="01:00:00"', html)
            self.assertIn('Intervalo entre parcelas (DIAS:HORAS:MINUTOS)', html)
            self.assertIn('Define o vencimento se o número de parcelas for 1', html)
            self.assertNotIn('name="payment_interval_days"', html)

    def test_loan_consultation_displays_omitted_zero_fields(self):
        loan_id = "A" * 64
        self.nodes[loan_id] = {"LedgerEntryType": "Loan", "PeriodicPayment": "100000000"}
        result = self.execute("borrower", "consult_loan", loan_id=loan_id)
        self.assertEqual(result["node"]["PaymentRemaining"], 0)
        self.assertEqual(result["node"]["PrincipalOutstanding"], "0")
        self.assertEqual(result["node"]["TotalValueOutstanding"], "0")
        self.assertNotIn("PaymentRemaining", self.nodes[loan_id])
        self.nodes[loan_id].update(PaymentRemaining=2, PrincipalOutstanding="200000000",
                                   TotalValueOutstanding="210000000")
        result = self.execute("borrower", "consult_loan", loan_id=loan_id)
        self.assertEqual(result["node"]["PaymentRemaining"], 2)
        self.assertEqual(result["node"]["PrincipalOutstanding"], "200000000")
        self.assertEqual(result["node"]["TotalValueOutstanding"], "210000000")

    def test_credential_requests_use_dropdowns_for_both_roles(self):
        for role in ("depositor", "borrower"):
            html = render_page(role)
            self.assertIn('data-widget="credential-request"', html)
            self.assertIn('name="issuer" data-source="issuer" required>', html)
            self.assertIn('name="credential_type" data-source="credential_type" required>', html)
            self.assertNotIn('<datalist', html)
            self.assertIn('<select ', html)

    def test_broker_consults_domain_and_its_on_ledger_rules(self):
        domain_id = "D" * 64
        owner = self.ctx.address("loan_broker")
        issuer = self.ctx.address("credential_issuer")
        self.nodes[domain_id] = {"LedgerEntryType": "PermissionedDomain", "Owner": owner,
                                 "Sequence": 25, "AcceptedCredentials": [
            {"Credential": {"Issuer": issuer, "CredentialType": "Tipo A".encode().hex().upper()}},
            {"Credential": {"Issuer": issuer, "CredentialType": "FF"}},
        ]}
        self.ledger.send.reset_mock()
        state = self.ctx.state.read()
        result = self.execute("loan-broker", "consult_domain", domain_id=domain_id)
        self.assertEqual(result["domain_id"], domain_id)
        self.assertEqual(result["owner"], owner)
        self.assertEqual(result["sequence"], 25)
        self.assertEqual(result["matching"], "any")
        self.assertEqual([r["credential_type"] for r in result["accepted_credentials"]], ["Tipo A", "FF"])
        self.assertEqual(result["ledger_hash"], "F" * 64)
        self.ledger.rpc.assert_called_with("ledger_entry", index=domain_id, ledger_hash="F" * 64)
        self.ledger.send.assert_not_called()
        self.assertEqual(self.ctx.state.read(), state)
        self.nodes[domain_id]["LedgerEntryType"] = "Vault"
        with self.assertRaisesRegex(ValueError, "Permissioned Domain"):
            self.execute("loan-broker", "consult_domain", domain_id=domain_id)
        with self.assertRaises(ValueError):
            self.execute("loan-broker", "consult_domain", domain_id="inválido")

    def test_documentation_refreshes_and_sanitizes_readme(self):
        from src.pistis.web.routes import documentation

        readme = self.root / "README.md"
        readme.write_text('# Teste\n\n<script>alert(1)</script>\n\n<a href="javascript:alert(1)" onclick="bad()">Link</a>', encoding="utf-8")
        with patch.object(documentation, "README_FILE", readme):
            html = render_page("documentation")
            self.assertIn('<h1 id="teste">Teste</h1>', html)
            self.assertNotIn("<script>alert", html)
            self.assertNotIn('href="javascript:', html)
            self.assertNotIn('onclick=', html)
            readme.write_text('# Atualizado', encoding="utf-8")
            self.assertIn('id="atualizado"', render_page("documentation"))

    def test_codec_and_local_signatures(self):
        ledger = Ledger("unused")
        ledger.rpc = Mock(side_effect=lambda method, **kw: {
            "account_info": {"account_data": {"Sequence": 1}},
            "fee": {"drops": {"base_fee": "10"}}, "ledger_current": {"ledger_current_index": 10},
        }[method])
        tx = ledger.sign_transaction({
            "TransactionType": "VaultCreate", "Asset": {"currency": "XRP"},
            "Flags": 0x10000, "DomainID": "1" * 64, "BorrowerDomainID": "2" * 64,
        }, self.wallets["loan_broker"])
        self.assertTrue(encode(tx))
        tx = ledger.sign_transaction({
            "TransactionType": "LoanSet", "LoanBrokerID": "3" * 64, "VaultID": "4" * 64,
            "Counterparty": self.wallets["borrower"].address, "PrincipalRequested": "100000000",
            "PaymentTotal": 1, "PaymentInterval": 86400,
        }, self.wallets["loan_broker"])
        signature = tx["TxnSignature"]
        signed = ledger.sign_counterparty(tx, self.wallets["borrower"], settings.COUNTERPARTY_PREFIX)
        self.assertEqual(signed["TxnSignature"], signature)
        self.assertTrue(encode(signed))

    def test_other_operations_and_payload_serialization(self):
        self.configure()
        self.execute("loan-broker", "set_borrower_domain")
        self.execute("loan-broker", "withdraw_cover", amount="1")
        self.execute("depositor", "withdraw", amount="1")
        self.execute("credential-issuer", "consult_credentials")
        self.execute("loan-broker", "consult_vault")
        self.execute("depositor", "consult_vault")
        self.execute("borrower", "consult_account")
        proposal = self.execute("loan-broker", "prepare_loan")["proposal"]
        self.execute("loan-broker", "discard_proposal", proposal_id=proposal["id"], proposal_fingerprint=proposal["fingerprint"])
        self.assertFalse(self.execute("loan-broker", "list_proposals")["proposals"])
        self.execute("loan-broker", "delete_loan_broker")
        self.execute("loan-broker", "delete_vault")
        for role in ("depositor", "borrower"):
            self.execute("loan-broker", "delete_permissioned_domain", subject_role=role)
        self.assertFalse(self.ctx.state.read())
        ledger = Ledger("unused")
        ledger.rpc = Mock(side_effect=lambda method, **kw: {
            "account_info": {"account_data": {"Sequence": 1}},
            "fee": {"drops": {"base_fee": "10"}}, "ledger_current": {"ledger_current_index": 10},
        }[method])
        for call in self.ledger.send.call_args_list:
            self.assertTrue(encode(ledger.sign_transaction(*call.args)))

    def test_multiple_issuers_and_types(self):
        issuer = self.wallets["credential_issuer"].address
        other = self.wallets["borrower"].address
        JsonStore(self.rules).write({"depositor": {"issuers": [
            {"address": issuer, "credentialTypes": ["A", "B", "A"]},
            {"address": other, "credentialTypes": ["A"]},
        ]}})
        self.execute("loan-broker", "create_depositor_domain")
        pairs = self.ledger.send.call_args.args[0]["AcceptedCredentials"]
        self.assertEqual([(p["Credential"]["Issuer"], p["Credential"]["CredentialType"]) for p in pairs],
                         [(issuer, "41"), (issuer, "42"), (other, "41")])

    def test_interface_logs_append_success_and_error_per_role(self):
        self.execute("loan-broker", "create_depositor_domain")
        with self.assertRaises(ValueError):
            self.execute("loan-broker", "create_depositor_domain")
        log = self.root / "application" / "loan_broker" / "logfile.jsonl"
        records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual([r["status"] for r in records], ["success", "error"])
        self.assertEqual(records[0]["hash"], "A" * 64)
        self.assertEqual(records[0]["source"], "interface")
        self.assertIn("depositor_domain_id", records[0]["identifiers"])
        self.execute("borrower", "consult_account")
        borrower_log = self.root / "application" / "borrower" / "logfile.jsonl"
        self.assertEqual(json.loads(borrower_log.read_text(encoding="utf-8"))["operation"], "consult_account")

    def test_manual_scripts_log_in_recipient_role(self):
        from tests.utils import common
        from tests.loan_broker import fund_account
        root = self.root / "manual"
        with patch.object(common, "TEST_LOG_ROOT", root), patch.object(fund_account, "address", return_value="unused"):
            with patch.object(fund_account, "send", return_value={}):
                fund_account.main()
            with patch.object(fund_account, "send", side_effect=RuntimeError("SECRET_SENTINEL")):
                with self.assertRaises(RuntimeError):
                    fund_account.main()
        log = root / "loan_broker" / common.LOG_FILE_NAME  # nome depende do perfil (N09)
        data = log.read_text(encoding="utf-8")
        records = [json.loads(line) for line in data.splitlines()]
        self.assertEqual([r["status"] for r in records], ["success", "error"])
        self.assertTrue(all(r["operation"] == "fund_account" and r["source"] == "tests" for r in records))
        self.assertNotIn("SECRET_SENTINEL", data)
        self.assertFalse((root / "genesis" / common.LOG_FILE_NAME).exists())

    def test_audit_excludes_secrets_and_resets_transient_rpc_failure(self):
        log = self.root / "audit.jsonl"
        with operation_log(log, "borrower", "sign_submit_loan", "interface"):
            capture_transaction({"TransactionType": "LoanSet", "LoanID": "1" * 64,
                                 "seed": "SECRET_SEED", "private_key": "SECRET_KEY",
                                 "TxnSignature": "SECRET_SIGNATURE",
                                 "CounterpartySignature": {"TxnSignature": "SECRET_COUNTERPARTY"}})
            capture_result({"error": "txnNotFound"})
            capture_result({"hash": "2" * 64, "validated": True, "ledger_index": 7,
                            "meta": {"TransactionResult": "tesSUCCESS"}})
        data = log.read_text(encoding="utf-8")
        record = json.loads(data)
        self.assertNotIn("SECRET", data)
        self.assertEqual(record["status"], "success")
        self.assertEqual(record["result"], "tesSUCCESS")
        self.assertEqual(record["ledger_index"], 7)
        self.assertIn("timestamp", record)

    def test_all_manual_operations_are_instrumented(self):
        import importlib
        from tests.utils.common import PROJECT_DIR
        count = 0
        for role in ("loan_broker", "tomador", "depositante", "emissor_de_credenciais"):
            for path in (PROJECT_DIR / "tests" / role).glob("*.py"):
                if path.name == "__init__.py":
                    continue
                module = importlib.import_module(f"tests.{role}.{path.stem}")
                self.assertTrue(hasattr(module.main, "__wrapped__"), str(path))
                count += 1
        # 30 = 28 scripts de operação anteriores + depositante/consult_policy.py
        # (consulta de linha de comando da T03, instrumentada, mas não exposta no
        # OPERATIONS da API web) + tomador/present_credential.py (VP do Tomador para o
        # Loan Broker, N05; canal off-chain por arquivo, também fora do OPERATIONS).
        self.assertEqual(count, 30)

    def test_domain_uses_only_selected_catalog_rules(self):
        rule = json.loads(self.rules.read_text(encoding="utf-8"))
        rule["depositor"]["issuers"][0]["credentialTypes"] = ["A", "B", "C"]
        from src.pistis.infrastructure.storage.json_store import JsonStore
        JsonStore(self.rules).write(rule)
        issuer = self.ctx.address("credential_issuer")
        self.execute("loan-broker", "create_depositor_domain", selected_credentials=json.dumps([
            {"issuer": issuer, "credential_type": "B"}, {"issuer": issuer, "credential_type": "B"},
        ]))
        pairs = self.ledger.send.call_args.args[0]["AcceptedCredentials"]
        self.assertEqual(pairs, [{"Credential": {"Issuer": issuer, "CredentialType": "42"}}])

    def test_domain_requires_selection_and_rejects_foreign_rules(self):
        for selected in ([], [{"issuer": self.ctx.address("credential_issuer"), "credential_type": "NotConfigured"}]):
            with self.assertRaises(ValueError):
                self.execute("loan-broker", "create_depositor_domain", selected_credentials=json.dumps(selected))
        self.ledger.send.assert_not_called()

    def test_rules_editor_validates_and_does_not_change_existing_domains(self):
        self.configure()
        before = self.ctx.state.read()
        self.ledger.send.reset_mock()
        rules = self.execute("loan-broker", "consult_rules")["rules"]
        rules["borrower"]["issuers"][0]["credentialTypes"] = ["NewType"]
        self.execute("loan-broker", "save_rules", rules=json.dumps(rules))
        self.assertEqual(self.ctx.pairs("borrower")[0][1], "NewType")
        self.assertEqual(before, self.ctx.state.read())
        self.ledger.send.assert_not_called()
        with self.assertRaises(ValueError):
            self.execute("loan-broker", "save_rules", rules='{"borrower": {}}')
        self.assertEqual(self.ctx.pairs("borrower")[0][1], "NewType")

    def test_request_updates_only_after_successful_issuance(self):
        request = self.execute("borrower", "request_credential")["request"]
        self.assertTrue((self.root / "application/credential_issuer/pending.jsonl").exists())
        with self.assertRaises(ValueError):
            self.execute("borrower", "request_credential")
        self.ledger.send.side_effect = LedgerError("tecNO_PERMISSION")
        with self.assertRaises(LedgerError):
            self.execute("credential-issuer", "issue_credential", request_id=request["id"])
        self.assertEqual(self.ctx.requests.read()[0]["status"], "pending")
        self.ledger.send.side_effect = self.result_for
        self.execute("credential-issuer", "issue_credential", request_id=request["id"], subject_address="must-not-be-used")
        self.assertEqual(self.ledger.send.call_args.args[0]["Subject"], self.ctx.address("borrower"))
        self.assertEqual(self.ctx.requests.read()[0]["status"], "issued")
        self.assertFalse(self.execute("credential-issuer", "list_requests")["requests"])

    def test_issuer_cannot_issue_another_issuers_request(self):
        self.execute("borrower", "request_credential", issuer=self.ctx.address("depositor"), credential_type="Other")
        self.assertFalse(self.execute("credential-issuer", "list_requests")["requests"])
        with self.assertRaises(ValueError):
            self.execute("credential-issuer", "issue_credential", request_id=self.ctx.requests.read()[0]["id"])
        self.ledger.send.assert_not_called()

    def test_pending_active_expiration_and_issuer_role_filters(self):
        for role in ("borrower", "depositor"):
            self.issue_for(role)
        pending = self.execute("borrower", "pending_credentials")["credentials"]
        self.assertEqual(len(pending), 1)
        self.assertFalse(self.execute("borrower", "active_credentials")["credentials"])
        self.execute("borrower", "accept_credential", credential_id=pending[0]["id"])
        self.assertFalse(self.execute("borrower", "pending_credentials")["credentials"])
        self.assertEqual(len(self.execute("borrower", "active_credentials")["credentials"]), 1)
        self.credentials[0]["Expiration"] = 99
        self.assertFalse(self.execute("borrower", "active_credentials")["credentials"])
        self.credentials[0]["Expiration"] = 100
        self.assertEqual(len(self.execute("borrower", "active_credentials")["credentials"]), 1)
        for role in ("borrower", "depositor"):
            items = self.execute("credential-issuer", "consult_credentials", subject_role=role)["credentials"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["subject"], self.ctx.address(role))

    def test_vault_query_resolves_both_ledger_policies(self):
        self.configure()
        for role in ("borrower", "depositor"):
            result = self.execute(role, "consult_vault")
            self.assertEqual(result["policies"]["depositor"]["credentials"][0]["credential_type"], "DepositorType")
            self.assertEqual(result["policies"]["borrower"]["credentials"][0]["credential_type"], "BorrowerType")
        self.assertTrue(all(c.kwargs.get("ledger_hash") == "F" * 64 for c in self.ledger.rpc.call_args_list if c.args[0] == "ledger_entry"))

    def test_borrower_initiates_broker_accepts_and_cannot_replay(self):
        self.configure()
        proposal = self.execute("borrower", "prepare_loan")["proposal"]
        self.assertEqual(proposal["terms"]["Account"], self.ctx.address("borrower"))
        self.assertEqual(proposal["terms"]["Counterparty"], self.ctx.address("loan_broker"))
        incoming = self.execute("loan-broker", "list_proposals")["proposals"]
        self.assertEqual(incoming[0]["direction"], "incoming")
        with self.assertRaises(ValueError):
            self.execute("borrower", "pay_loan", loan_id="1" * 64)
        values = {"proposal_id": proposal["id"], "proposal_fingerprint": proposal["fingerprint"]}
        self.execute("loan-broker", "accept_proposal", **values)
        self.assertEqual(self.ledger.sign_counterparty.call_args.args[1].address, self.ctx.address("loan_broker"))
        with self.assertRaises(ValueError):
            self.execute("loan-broker", "accept_proposal", **values)

    def test_proposals_are_filtered_and_sequence_locked_per_initiator(self):
        self.configure()
        self.execute("borrower", "prepare_loan")
        self.execute("loan-broker", "prepare_loan")
        self.assertEqual(len(self.execute("borrower", "list_proposals")["proposals"]), 2)
        with self.assertRaises(ValueError):
            self.execute("borrower", "prepare_loan")
        self.wallets["borrower"] = Wallet.create()
        self.assertFalse(self.execute("borrower", "list_proposals")["proposals"])

    def test_legacy_proposal_is_not_lost(self):
        tx = {"TransactionType": "LoanSet", "Account": self.ctx.address("loan_broker"),
              "Counterparty": self.ctx.address("borrower"), "VaultID": "1" * 64, "LoanBrokerID": "2" * 64}
        self.ctx.pending.write(tx)
        record = self.execute("borrower", "list_proposals")["proposals"][0]
        self.execute("borrower", "sign_submit_loan", proposal_id=record["id"], proposal_fingerprint=record["fingerprint"])
        self.assertFalse(self.ctx.pending.read())
        self.assertEqual(self.ctx.proposals.read()[0]["status"], "accepted")

    def test_logs_screen_and_removed_widgets(self):
        self.execute("borrower", "consult_account")
        log_path = self.ctx.log_root / "borrower" / "logfile.jsonl"
        before = log_path.read_bytes()
        result = self.execute("borrower", "consult_logs")
        self.execute("borrower", "consult_logs")
        self.assertEqual(log_path.read_bytes(), before)
        self.assertEqual(result["source"], "application")
        self.assertEqual(result["entries"][0]["operation"], "consult_account")
        for slug in api.ROLE_NAMES:
            html = render_page(slug)
            self.assertIn('>Logs</button>', html)
            self.assertNotIn('name="log_source"', html)
            self.assertNotIn('>Conta</button>', html)
            self.assertNotIn('id="policy-summary"', html)
            self.assertNotIn('id="proposal-summary"', html)
        with self.assertRaises(ValueError):
            self.execute("borrower", "consult_logs", log_source="../../")
        self.assertEqual(log_path.read_bytes(), before)

    def test_reading_empty_logs_does_not_create_a_file(self):
        for role, folder in api.ROLE_NAMES.items():
            result = self.execute(role, "consult_logs")
            self.assertEqual(result["entries"], [])
            self.assertFalse((self.ctx.log_root / folder / "logfile.jsonl").exists())

    def test_http_accesses_are_appended_to_jsonl_and_shown_on_stderr(self):
        logfile = self.root / "web-logfile.jsonl"
        logfile.write_text('{"existing": true}\n', encoding="utf-8")
        output = io.StringIO()
        with patch("src.pistis.web.app.HTTP_LOG_FILE", logfile), redirect_stderr(output):
            with ThreadingHTTPServer(("127.0.0.1", 0), PistisHandler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_port}/poc-pistis"
                    opener = build_opener(ProxyHandler({}))
                    with opener.open(base + "/?token=SECRET_SENTINEL") as response:
                        response.read()
                    with opener.open(base + "/static/style.css") as response:
                        response.read()
                    with self.assertRaises(HTTPError):
                        opener.open(base + "/not-found")
                finally:
                    server.shutdown()
                    thread.join()
        records = [json.loads(line) for line in logfile.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(records[0], {"existing": True})
        self.assertEqual([record["status"] for record in records[1:]], [200, 200, 404])
        self.assertEqual(records[1]["path"], "/poc-pistis/")
        self.assertEqual(records[1]["method"], "GET")
        self.assertEqual(records[1]["client_ip"], "127.0.0.1")
        self.assertTrue(records[1]["timestamp"].endswith("+00:00"))
        self.assertNotIn("SECRET_SENTINEL", logfile.read_text(encoding="utf-8"))
        self.assertIn('GET /poc-pistis/', output.getvalue())
        self.assertIn('GET /poc-pistis/static/style.css HTTP/1.1" 200', output.getvalue())
        self.assertIn('GET /poc-pistis/not-found HTTP/1.1" 404', output.getvalue())

    def test_http_routes_and_origin_protection(self):
        class QuietHandler(PistisHandler):
            def log_message(self, *args):
                pass

            def log_request(self, *args):
                pass

        with patch.object(api, "Context", return_value=self.ctx):
            with ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_port}/poc-pistis"
                    opener = build_opener(ProxyHandler({}))
                    with opener.open(base + "/api/context") as response:
                        self.assertIn("accounts", json.load(response))
                    for slug in PAGES:
                        with opener.open(base + "/" + slug) as response:
                            self.assertEqual(response.status, 200)
                            policy = response.headers["Content-Security-Policy"]
                            self.assertEqual("style-src 'self' 'unsafe-inline'" in policy, slug == "flow")
                    for _, filename in DIAGRAMS:
                        with opener.open(base + "/diagrams/" + filename) as response:
                            self.assertEqual(response.read(), (DIAGRAMS_DIR / filename).read_bytes())
                    for asset in ("flow.js", "vendor/mermaid.min.js", "theme.js", "theme.css"):
                        with opener.open(base + "/static/" + asset) as response:
                            self.assertEqual(response.status, 200)
                    with self.assertRaises(HTTPError) as error:
                        opener.open(base + "/diagrams/not-allowed.mermaid")
                    self.assertEqual(error.exception.code, 404)
                    headers = {"Content-Type": "application/json", "X-Pistis-Request": "1", "Origin": base.removesuffix("/poc-pistis")}
                    selected = json.dumps({"selected_credentials": json.dumps([{"issuer": i, "credential_type": t} for i, t in self.ctx.pairs("depositor")])}).encode()
                    request = Request(base + "/api/loan-broker/create_depositor_domain", data=selected, headers=headers)
                    with opener.open(request) as response:
                        self.assertEqual(json.load(response)["result"]["result"], "tesSUCCESS")
                    self.ledger.send.reset_mock()
                    bad = Request(base + "/api/depositor/deposit", data=b"{}", headers={**headers, "Origin": "http://attacker.invalid"})
                    with self.assertRaises(HTTPError) as error:
                        opener.open(bad)
                    self.assertEqual(error.exception.code, 403)
                    self.ledger.send.assert_not_called()
                    with api.LOCK:
                        with self.assertRaises(HTTPError) as error:
                            opener.open(Request(base + "/api/depositor/deposit", data=b"{}", headers=headers))
                        self.assertEqual(error.exception.code, 409)
                finally:
                    server.shutdown()
                    thread.join()


if __name__ == "__main__":
    unittest.main()
