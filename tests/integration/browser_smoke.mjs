// Chrome DevTools Protocol via the built-in Node WebSocket; no npm dependencies.
import assert from 'node:assert/strict';

const [base, target] = process.argv.slice(2);
const socket = new WebSocket(target);
await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
let sequence = 0;
const pending = new Map();
const errors = [];
function command(method, params = {}) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    pending.set(id, {resolve, reject});
    socket.send(JSON.stringify({id, method, params}));
  });
}
socket.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.id) {
    const promise = pending.get(message.id);
    if (!promise) return;
    pending.delete(message.id);
    if (message.error) promise.reject(new Error(JSON.stringify(message.error)));
    else promise.resolve(message.result);
  } else if (message.method === 'Page.javascriptDialogOpening') {
    command('Page.handleJavaScriptDialog', {accept: true}).catch(error => errors.push(error.message));
  } else if (message.method === 'Runtime.exceptionThrown') {
    errors.push(JSON.stringify(message.params.exceptionDetails));
  } else if (message.method === 'Network.loadingFailed' && message.params.type === 'Fetch') {
    errors.push(JSON.stringify(message.params));
  }
};
async function evaluate(expression) {
  const response = await command('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
  if (response.exceptionDetails) throw new Error(JSON.stringify(response.exceptionDetails));
  return response.result.value;
}
async function wait(expression) {
  const deadline = Date.now() + 12000;
  while (Date.now() < deadline) {
    if (await evaluate(expression)) return;
    await new Promise(resolve => setTimeout(resolve, 60));
  }
  throw new Error('Timeout: ' + expression + '\n' + JSON.stringify(errors) + '\n' + await evaluate('document.body.innerText'));
}
async function visit(role) {
  await command('Page.navigate', {url: base + '/' + role});
  await wait('typeof context !== "undefined" && context !== null && document.querySelector("form[data-role]")?.dataset.role === ' + JSON.stringify(role));
  assert.equal(await evaluate('[...document.querySelectorAll("[role=tab]")].some(t => t.textContent === "Conta")'), false);
}
async function tab(label) {
  await evaluate('[...document.querySelectorAll("[role=tab]")].find(t => t.textContent === ' + JSON.stringify(label) + ').click()');
}
async function click(operation) {
  await evaluate('document.querySelector("[data-operation=' + operation + ']").click()');
}
async function done(fragment) {
  await wait('!busy && document.getElementById("dialog-result").textContent.includes(' + JSON.stringify(fragment) + ')');
  if (await evaluate('document.documentElement.dataset.theme === "dark"')) {
    assert.equal(await evaluate('getComputedStyle(document.getElementById("operation-dialog")).backgroundColor'), 'rgb(36, 36, 36)');
    assert.equal(await evaluate('getComputedStyle(document.getElementById("dialog-result")).backgroundColor'), 'rgb(24, 24, 24)');
    assert.equal(await evaluate('getComputedStyle(document.getElementById("dialog-result")).color'), 'rgb(231, 231, 231)');
  }
}
async function selectFirst() {
  await wait('document.querySelector("#dialog-content input") !== null && !busy');
  await evaluate('document.querySelector("#dialog-content input").click()');
  await evaluate('document.querySelector("#dialog-content .dialog-actions button").click()');
}
async function close() {
  await evaluate('document.getElementById("operation-dialog").close()');
}
try {
  await command('Page.enable');
  await command('Runtime.enable');
  await command('Network.enable');
  await command('Emulation.setTimezoneOverride', {timezoneId: 'America/Sao_Paulo'});
  await command('Emulation.setEmulatedMedia', {features: [{name: 'prefers-color-scheme', value: 'light'}]});
  await command('Emulation.setDeviceMetricsOverride', {width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false});
  await command('Page.navigate', {url: base + '/documentation'});
  await wait('document.querySelector(".documentation table") !== null');
  assert.equal(await evaluate('formatCredentialExpiration(null)'), 'Sem expiração');
  assert.equal(await evaluate('formatCredentialExpiration(undefined)'), 'Sem expiração');
  const expiration = await evaluate('formatCredentialExpiration((Date.UTC(2026, 10, 23, 20) - Date.UTC(2000, 0, 1)) / 1000)');
  assert.ok(expiration.includes('23/11/2026') && expiration.includes('17:00:00'));
  assert.equal(await evaluate('credentialExpirationFromLocal("")'), '');
  const timestamp = await evaluate('credentialExpirationFromLocal("2026-11-23T17:00")');
  assert.equal(Number(timestamp), (Date.UTC(2026, 10, 23, 20) - Date.UTC(2000, 0, 1)) / 1000);
  assert.equal(await evaluate('paymentIntervalSeconds("01:02:30")'), '95400');
  assert.equal(await evaluate('paymentIntervalSeconds("00:00:01")'), '60');
  for (const value of ['', '00:00:00', '01:24:00', '00:00:60', '86400']) {
    assert.equal(await evaluate('(() => {try {paymentIntervalSeconds(' + JSON.stringify(value) + '); return false;} catch {return true;}})()'), true);
  }
  assert.equal(await evaluate('formatCredentialExpiration(Number(credentialExpirationFromLocal("2026-11-23T17:00")))'), expiration);
  assert.equal(await evaluate('document.querySelector("nav a:last-child").textContent'), 'Documentação');
  assert.equal(await evaluate('document.querySelector("nav a[aria-current=page]").textContent'), 'Documentação');
  assert.equal(await evaluate('document.querySelectorAll(".documentation pre").length > 0'), true);
  assert.equal(await evaluate('document.documentElement.dataset.theme'), 'light');
  await evaluate('document.getElementById("theme-toggle").click()');
  assert.equal(await evaluate('document.documentElement.dataset.theme'), 'dark');
  assert.equal(await evaluate('localStorage.getItem("pistis-theme")'), 'dark');
  assert.equal(await evaluate('document.getElementById("theme-toggle").getAttribute("aria-pressed")'), 'true');
  assert.equal(await evaluate('getComputedStyle(document.querySelector(".panel")).backgroundColor'), 'rgb(36, 36, 36)');
  await command('Page.navigate', {url: base + '/'});
  await wait('document.querySelector("a.journey") !== null');
  assert.equal(await evaluate('document.documentElement.dataset.theme'), 'dark');
  await evaluate('document.querySelector("a.journey").click()');
  await wait('document.querySelectorAll(".flow-part[data-rendered] svg").length === 3');
  await wait('document.querySelectorAll(".flow-part[data-theme=dark]").length === 3');
  await evaluate('document.getElementById("theme-toggle").click()');
  await wait('document.querySelectorAll(".flow-part[data-theme=light]").length === 3');
  assert.equal(await evaluate('localStorage.getItem("pistis-theme")'), 'light');
  await evaluate('document.getElementById("theme-toggle").click()');
  await wait('document.querySelectorAll(".flow-part[data-theme=dark]").length === 3');
  assert.equal(await evaluate('document.querySelectorAll(".flow-tools a").length'), 0);
  await evaluate('document.querySelector("[data-zoom=in]").click()');
  assert.equal(await evaluate('document.querySelector("[data-zoom=reset]").textContent'), '150%');
  await evaluate('document.querySelector("[data-zoom=reset]").click()');
  assert.equal(await evaluate('document.querySelector("[data-zoom=reset]").textContent'), '100%');
  assert.equal(await evaluate('new Set([...document.querySelectorAll(".flow-part")].map(p => p.getBoundingClientRect().top)).size'), 1);
  await command('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: false});
  assert.equal(await evaluate('getComputedStyle(document.querySelector(".flow-grid")).gridTemplateColumns.split(" ").length'), 1);
  assert.equal(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'), true);
  await command('Emulation.setDeviceMetricsOverride', {width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false});
  await visit('loan-broker');
  await tab('Política');
  await wait('document.querySelectorAll(".issuer-row").length === 2');
  await click('save_rules'); await done('saved'); await close();
  await tab('Domínios');
  for (const op of ['create_depositor_domain', 'create_borrower_domain']) {
    await click(op); await selectFirst(); await done('tesSUCCESS'); await close();
  }
  await tab('Consulta');
  for (const key of ['depositor_domain_id', 'borrower_domain_id']) {
    await evaluate('document.querySelector("[name=domain_id]").value = context.state[' + JSON.stringify(key) + ']');
    await click('consult_domain'); await done('accepted_credentials');
    assert.equal(await evaluate('JSON.parse(document.getElementById("dialog-result").textContent).accepted_credentials.length'), 1);
    await close();
  }
  for (const [label, op] of [['Vault', 'create_private_vault'], ['Loan Broker', 'set_loan_broker'], ['Cobertura', 'deposit_cover']]) {
    await tab(label); await click(op); await done('tesSUCCESS'); await close();
  }
  for (const role of ['depositor', 'borrower']) {
    await visit(role); await tab('Solicitar Credencial');
    await evaluate(`(() => {
      const first = context.policies[pageRole][0];
      context.policies[pageRole] = [first, {...first, credential_type: 'SegundoTipo'},
        {issuer: context.accounts['loan-broker'], credential_type: 'OutroEmissorTipo'}];
      fillForms();
    })()`);
    assert.equal(await evaluate('document.querySelector("[name=issuer]").options.length'), 2);
    assert.equal(await evaluate('document.querySelector("[name=credential_type]").options.length'), 2);
    await evaluate('document.querySelector("[name=credential_type]").value = "SegundoTipo"; fillForms()');
    assert.equal(await evaluate('document.querySelector("[name=credential_type]").value'), 'SegundoTipo');
    await evaluate(`(() => {
      const issuer = document.querySelector('[name=issuer]'); issuer.selectedIndex = 1;
      issuer.dispatchEvent(new Event('change'));
    })()`);
    assert.equal(await evaluate('document.querySelector("[name=credential_type]").value'), 'OutroEmissorTipo');
    assert.equal(await evaluate('document.querySelector("[name=credential_type]").options.length'), 1);
    await evaluate('context.policies[pageRole] = []; fillForms()');
    assert.equal(await evaluate('document.querySelector("form[data-widget=credential-request]").checkValidity()'), false);
    await evaluate('refreshContext()');
    await click('request_credential'); await done('requested'); await close();
  }
  await visit('credential-issuer');
  for (let i = 0; i < 2; i++) {
    await tab('Verificar Pedidos'); await click('list_requests'); await selectFirst();
    assert.equal(await evaluate('document.querySelector("[name=expiration]").type'), 'datetime-local');
    await evaluate('document.querySelector("[name=expiration]").value = ' + JSON.stringify(i === 0 ? '2026-12-31T23:59' : ''));
    await click('issue_credential'); await done('tesSUCCESS'); await close();
  }
  for (const role of ['depositor', 'borrower']) {
    await visit(role); await tab('Credenciais Pendentes'); await click('pending_credentials');
    await wait('document.querySelector("#dialog-content input") !== null && !busy');
    const credentialText = await evaluate('document.getElementById("dialog-content").textContent');
    assert.equal(credentialText.includes('Expiração (XRPL)'), false);
    if (role === 'depositor') {
      assert.ok(credentialText.includes('31/12/2026') && credentialText.includes('23:59:00'));
    } else {
      assert.ok(credentialText.includes('Expiração: Sem expiração'));
    }
    await selectFirst(); await done('tesSUCCESS'); await close();
    await tab('Verificar Credenciais'); await click('active_credentials'); await done('accepted'); await close();
    await tab('Consultar Vault'); await click('consult_vault'); await done('policies'); await close();
    if (role === 'depositor') {
      await tab('Depósito'); await click('deposit'); await done('tesSUCCESS'); await close();
    }
  }
  await visit('loan-broker'); await tab('Originação');
  await click('prepare_loan');
  await evaluate('document.querySelector("[name=payment_interval]").value="01:02:30"');
  await click('prepare_loan'); await done('prepared');
  assert.equal(await evaluate('JSON.parse(document.getElementById("dialog-result").textContent).proposal.terms.PaymentInterval'), 95400);
  await close();
  await visit('borrower'); await tab('Originação'); await click('list_proposals');
  await selectFirst(); await done('tesSUCCESS'); await close();
  await tab('Pagamento'); await click('pay_loan'); await done('tesSUCCESS'); await close();
  await tab('Encerramento'); await click('delete_loan'); await done('tesSUCCESS'); await close();
  await tab('Originação'); await click('prepare_loan'); await click('prepare_loan'); await done('prepared');
  assert.equal(await evaluate('JSON.parse(document.getElementById("dialog-result").textContent).proposal.terms.PaymentInterval'), 86400);
  await close();
  await visit('loan-broker'); await tab('Originação'); await click('list_proposals');
  await selectFirst(); await done('tesSUCCESS'); await close();
  await tab('Logs');
  await wait('!busy && document.querySelector("[data-log-content]").textContent.includes("accept_proposal")');
  assert.deepEqual(errors, []);
  console.log('OK: navegador validou tela de fluxo, tres diagramas, zoom, layout responsivo, editor, dominios, credenciais, Vault, propostas e logs; ledger simulado.');
} finally {
  socket.close();
}
