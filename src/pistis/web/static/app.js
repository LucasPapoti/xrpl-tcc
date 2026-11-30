(() => {
  const sidebar = document.getElementById('navigation-sidebar');
  const toggle = document.getElementById('navigation-toggle');
  const key = 'pistis-navigation-collapsed';
  let collapsed = false;
  try { collapsed = localStorage.getItem(key) === 'true'; } catch (_) { /* Optional persistence. */ }
  function applyNavigation() {
    sidebar.hidden = collapsed;
    document.documentElement.dataset.navigationCollapsed = String(collapsed);
    toggle.setAttribute('aria-expanded', String(!collapsed));
    const label = collapsed ? 'Expandir menu de navegação' : 'Recolher menu de navegação';
    toggle.setAttribute('aria-label', label);
    toggle.title = label;
  }
  toggle.addEventListener('click', () => {
    collapsed = !collapsed;
    try { localStorage.setItem(key, String(collapsed)); } catch (_) { /* Optional persistence. */ }
    applyNavigation();
  });
  applyNavigation();
})();

document.querySelectorAll('[role="tab"]').forEach(tab => {
  tab.addEventListener('click', () => activate(tab));
  tab.addEventListener('keydown', event => {
    const tabs = [...document.querySelectorAll('[role="tab"]')];
    let index = tabs.indexOf(tab);
    if (event.key === 'ArrowRight') index = (index + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') index = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') index = 0;
    else if (event.key === 'End') index = tabs.length - 1;
    else return;
    event.preventDefault(); activate(tabs[index]); tabs[index].focus();
  });
});
function activate(tab) {
  document.querySelectorAll('[role="tab"]').forEach(item => {
    const selected = item === tab;
    item.setAttribute('aria-selected', String(selected));
    item.tabIndex = selected ? 0 : -1;
    document.getElementById(item.getAttribute('aria-controls')).hidden = !selected;
  });
  const panel = document.getElementById(tab.getAttribute('aria-controls'));
  const form = panel.querySelector('form[data-widget="logs"]');
  if (form && !busy) form.requestSubmit(form.querySelector('[data-operation="consult_logs"]'));
}
const dialog = document.getElementById('operation-dialog');
const message = document.getElementById('dialog-message');
const resultView = document.getElementById('dialog-result');
const dialogContent = document.getElementById('dialog-content');
const confirmationDialog = document.getElementById('confirmation-dialog');
const prefix = '/poc-pistis/api';
const pageRole = document.querySelector('form[data-role]')?.dataset.role;
let context = null;
let busy = false;
let refreshing = null;

document.getElementById('close-dialog').addEventListener('click', () => dialog.close());
document.getElementById('confirm-operation').addEventListener('click', () => confirmationDialog.close('confirmed'));
document.getElementById('close-confirmation').addEventListener('click', () => confirmationDialog.close('cancelled'));
function confirmOperation(title, text) {
  if (confirmationDialog.open) return Promise.resolve(false);
  document.getElementById('confirmation-title').textContent = title;
  document.getElementById('confirmation-message').textContent = text;
  confirmationDialog.returnValue = '';
  return new Promise(resolve => {
    confirmationDialog.addEventListener('close', () => resolve(confirmationDialog.returnValue === 'confirmed'), {once: true});
    confirmationDialog.showModal();
    document.getElementById('close-confirmation').focus();
  });
}
function element(tag, text, className) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (className) item.className = className;
  return item;
}
function showDialog(title, text = '') {
  dialog.classList.remove('expanded-logs');
  document.getElementById('dialog-title').textContent = title;
  message.textContent = text;
  resultView.textContent = '';
  dialogContent.replaceChildren();
  if (!dialog.open) dialog.showModal();
}
document.querySelectorAll('[data-expand-logs]').forEach(button => {
  button.addEventListener('click', () => {
    if (busy) return;
    const logs = button.closest('form').querySelector('[data-log-content]');
    showDialog('Logs completos');
    dialog.classList.add('expanded-logs');
    resultView.textContent = logs.textContent;
  });
});
function openDidOperation(operation) {
  if (busy) return;
  const source = document.querySelector(`template[data-did-operation="${operation}"]`);
  if (!source) return;
  showDialog(source.dataset.didTitle, source.dataset.didDescription);
  dialogContent.append(source.content.cloneNode(true));
  const form = dialogContent.querySelector('form[data-did-modal]');
  form.addEventListener('submit', submitOperation);
  form.querySelector('[data-issuer-suggestions]')?.addEventListener('change', event => {
    if (!event.target.value) return;
    const input = form.elements.namedItem('issuer');
    input.value = event.target.value;
    delete input.dataset.automatic;
    input.focus();
  });
  fillForms();
  form.querySelector('input, select, textarea')?.focus();
}
function roleOf(form) {
  return form.elements.namedItem('subject_role')?.value || pageRole;
}
function setAutomatic(input, value, force = false) {
  const next = String(value ?? '');
  if (force || input.readOnly || !input.value || input.value === input.dataset.automatic) {
    input.value = next;
    input.dataset.automatic = next;
  }
}
function fillCredentialRequest(form, policy) {
  function options(select, values, preferred, emptyLabel) {
    const unique = [...new Set(values)];
    const selected = unique.includes(select.value) ? select.value
      : unique.includes(preferred) ? preferred : unique[0] || '';
    const choices = unique.length ? unique : [''];
    select.replaceChildren(...choices.map(value => {
      const option = element('option', value || emptyLabel);
      option.value = value;
      return option;
    }));
    select.value = selected;
  }
  const issuer = form.elements.namedItem('issuer');
  options(issuer, policy.map(pair => pair.issuer), context.accounts['emissor-de-credenciais'], 'Nenhum emissor configurado');
  options(form.elements.namedItem('credential_type'),
    policy.filter(pair => pair.issuer === issuer.value).map(pair => pair.credential_type),
    '', 'Nenhum tipo disponível');
}
function fillForms(forceSubject = null) {
  if (!context) return;
  document.querySelectorAll('form[data-role]').forEach(form => {
    const role = roleOf(form);
    if (form.dataset.widget === 'credential-request') {
      fillCredentialRequest(form, context.policies[role] || []);
      return;
    }
    const issuer = form.elements.namedItem('issuer')?.value || context.accounts['emissor-de-credenciais'];
    const policy = context.policies[role] || [];
    const kind = policy.find(pair => pair.issuer === issuer)?.credential_type || '';
    form.querySelectorAll('[data-source]').forEach(input => {
      const source = input.dataset.source;
      let value;
      if (source.startsWith('state.')) value = context.state[source.slice(6)];
      else if (source === 'did_uri') value = context.did_uris?.[pageRole];
      else if (source === 'issuer') value = context.accounts['emissor-de-credenciais'];
      else if (source === 'tomador_address') value = context.accounts.tomador;
      else if (source === 'broker_address') value = context.accounts['loan-broker'];
      else if (source === 'subject_address') value = context.accounts[role];
      else if (source === 'credential_type') value = kind;
      else return;
      setAutomatic(input, value, form === forceSubject && ['subject_address', 'credential_type'].includes(source));
    });
    ['issuer', 'credential_type'].forEach(name => {
      const input = form.elements.namedItem(name);
      const list = input && document.getElementById(input.id + '-options');
      if (!list) return;
      const options = name === 'issuer' ? policy.map(p => p.issuer)
        : policy.filter(p => p.issuer === issuer).map(p => p.credential_type);
      list.replaceChildren(...[...new Set(options)].map(value => {
        const option = element('option'); option.value = value; return option;
      }));
    });
    const suggestions = form.querySelector('[data-issuer-suggestions]');
    if (suggestions) {
      const suggestedPolicy = pageRole === 'loan-broker'
        ? [...(context.policies.depositante || []), ...(context.policies.tomador || [])] : policy;
      const issuers = [...new Set(suggestedPolicy.map(pair => pair.issuer))];
      const placeholder = element('option', issuers.length ? 'Selecionar emissor sugerido…' : 'Nenhum emissor configurado');
      placeholder.value = '';
      suggestions.replaceChildren(placeholder, ...issuers.map(address => {
        const option = element('option', address);
        option.value = address;
        return option;
      }));
      suggestions.value = issuers.includes(form.elements.namedItem('issuer').value)
        ? form.elements.namedItem('issuer').value : '';
    }
  });
  const editor = document.querySelector('[data-policy-editor]');
  if (editor && !editor.dataset.loaded) renderPolicyEditor(editor);
}
async function refreshContext() {
  if (refreshing) return refreshing;
  refreshing = loadContext().finally(() => { refreshing = null; });
  return refreshing;
}
async function loadContext() {
  const warning = document.getElementById('context-warning');
  try {
    const response = await fetch(prefix + '/context' + (pageRole ? '?role=' + encodeURIComponent(pageRole) : ''), {cache: 'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Não foi possível atualizar o contexto.');
    context = data;
    fillForms();
    if (pageRole) {
      document.getElementById('account-address').textContent = data.accounts[pageRole] || 'Conta não configurada';
      renderAccountIdentity(data.account_identity);
      document.querySelectorAll('[data-context]').forEach(item => {
        item.textContent = data.state[item.dataset.context] || 'Não registrado';
      });
      warning.textContent = data.warnings.join(' ');
    }
    return true;
  } catch (error) {
    if (warning) warning.textContent = error.message;
    return false;
  }
}
function renderAccountIdentity(info) {
  const details = document.getElementById('account-identity');
  details.replaceChildren();
  if (!info) return;
  function entry(label, value) {
    details.append(element('dt', label), element('dd', value || 'Não publicado'));
  }
  entry('DID no ledger', info.did_status === 'Registrado' ? info.did : info.did_status);
  entry('URI do documento DID · IPFS', info.did_uri);
  if (pageRole === 'emissor-de-credenciais') entry('URI da metodologia · IPFS', info.methodology_uri);
  if (['depositante', 'tomador'].includes(pageRole)) {
    details.append(element('dt', 'VCs de resultado · IPFS'));
    if (!info.vc_uris.length) details.append(element('dd', info.credentials_status || 'Não foi possível consultar as VCs no ledger.'));
    for (const vc of info.vc_uris) {
      const item = element('dd');
      item.append(element('div', 'Emissor: ' + vc.issuer), element('div', 'Tipo: ' + vc.credential_type),
        element('div', vc.expired ? 'Expirada' : vc.accepted ? 'Aceita' : 'Pendente de aceite'), element('div', vc.uri));
      details.append(item);
    }
  }
}
function addIssuer(section, rule = {address: '', credentialTypes: []}) {
  const row = element('div', null, 'issuer-row');
  const addressLabel = element('label', 'Endereço do Emissor');
  const address = element('input'); address.value = rule.address; address.dataset.issuerAddress = '';
  addressLabel.append(address);
  const typeLabel = element('label', 'Tipos aceitos (um por linha)');
  const types = element('textarea'); types.rows = 3; types.value = rule.credentialTypes.join('\n'); types.dataset.issuerTypes = '';
  typeLabel.append(types);
  const remove = element('button', 'Remover emissor', 'button');
  remove.type = 'button'; remove.addEventListener('click', () => row.remove());
  row.append(addressLabel, typeLabel, remove); section.querySelector('.issuer-rows').append(row);
}
function renderPolicyEditor(editor) {
  editor.replaceChildren(); editor.dataset.loaded = '1';
  ['depositante', 'tomador'].forEach(role => {
    const section = element('section', null, 'policy-group'); section.dataset.policyRole = role;
    section.append(element('h4', role === 'depositante' ? 'Depositantes' : 'Tomadores'), element('div', null, 'issuer-rows'));
    (context.rules[role]?.issuers || []).forEach(rule => addIssuer(section, rule));
    const add = element('button', 'Adicionar emissor', 'button'); add.type = 'button';
    add.addEventListener('click', () => addIssuer(section));
    section.append(add); editor.append(section);
  });
  const reload = element('button', 'Recarregar regras do arquivo', 'button'); reload.type = 'button';
  reload.addEventListener('click', async () => {
    if (await confirmOperation('Recarregar regras', 'Descartar alterações não salvas do editor?')
        && await refreshContext()) renderPolicyEditor(editor);
  });
  editor.append(reload);
}
function editedRules() {
  const rules = structuredClone(context.rules);
  document.querySelectorAll('[data-policy-role]').forEach(section => {
    rules[section.dataset.policyRole] = {issuers: [...section.querySelectorAll('.issuer-row')].map(row => ({
      address: row.querySelector('[data-issuer-address]').value.trim(),
      credentialTypes: row.querySelector('[data-issuer-types]').value.split('\n').map(s => s.trim()).filter(Boolean),
    }))};
  });
  return rules;
}
function selectedRows(title, items, describe, buttons, multiple = false) {
  showDialog(title, items.length ? 'Selecione uma opção e confira os dados.' : 'Nenhum registro encontrado.');
  const controls = [];
  items.forEach((item, index) => {
    const row = element('label', null, 'selection-row');
    const input = element('input'); input.type = multiple ? 'checkbox' : 'radio'; input.name = 'dialog-selection'; input.value = String(index);
    row.append(input, element('pre', describe(item)));
    dialogContent.append(row); controls.push(input);
  });
  if (!items.length) return;
  const footer = element('div', null, 'dialog-actions');
  buttons.forEach(([label, action]) => {
    const button = element('button', label, 'button primary'); button.type = 'button';
    button.addEventListener('click', () => {
      const chosen = controls.filter(c => c.checked).map(c => items[Number(c.value)]);
      if (!chosen.length) { message.textContent = 'Selecione ao menos uma opção.'; return; }
      action(multiple ? chosen : chosen[0]);
    });
    footer.append(button);
  });
  dialogContent.append(footer);
}
function requestDescription(r) {
  return (r.subject_role === 'tomador' ? 'Tomador' : 'Depositante') + '\nSolicitante: ' + r.subject
    + '\nEmissor: ' + r.issuer + '\nTipo: ' + r.credential_type + '\nPedido: ' + r.id;
}
function downloadDocument(item) {
  const blob = new Blob([JSON.stringify(item.document, null, 2)], {type: 'application/json'});
  const url = URL.createObjectURL(blob);
  const link = element('a'); link.href = url; link.download = item.filename;
  link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function showRequests(form, requests) {
  showDialog('Pedidos de credencial', requests.length ? 'Selecione um pedido para examinar a VP.' : 'Nenhum registro encontrado.');
  const grid = element('div', null, 'request-vp-grid');
  const list = element('div'); const preview = element('section');
  grid.append(list, preview); dialogContent.append(grid);
  requests.forEach(request => {
    const button = element('button', requestDescription(request), 'button request-choice');
    button.type = 'button';
    button.addEventListener('click', async () => {
      preview.replaceChildren(element('p', 'Carregando VP…'));
      try {
        const response = await fetch(prefix + '/emissor-de-credenciais/consult_request', {
          method: 'POST', headers: {'Content-Type': 'application/json', 'X-Pistis-Request': '1'},
          body: JSON.stringify({request_id: request.id}),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Não foi possível abrir a VP.');
        const selected = element('button', 'Usar pedido na emissão', 'button'); selected.type = 'button';
        selected.addEventListener('click', () => useRequest(request));
        if (!data.result.vp) {
          preview.replaceChildren(element('h3', 'Pedido sem VP anexada'),
            element('p', 'A VP ao Emissor é opcional.'), selected);
          return;
        }
        const download = element('button', 'Baixar VP', 'button'); download.type = 'button';
        download.addEventListener('click', () => perform(form, 'download_vp', {request_id: request.id}));
        preview.replaceChildren(element('h3', 'VP associada ao pedido'),
          element('pre', JSON.stringify(data.result.vp, null, 2)), download, selected);
      } catch (error) { preview.replaceChildren(element('p', error.message)); }
    });
    list.append(button);
  });
}
function useRequest(request) {
  const form = document.querySelector('[name="request_id"]').form;
  const values = {request_id: request.id, request_subject: request.subject,
    request_role: request.subject_role === 'tomador' ? 'Tomador' : 'Depositante', request_type: request.credential_type};
  Object.entries(values).forEach(([key, value]) => { form.elements.namedItem(key).value = value; });
  const panel = form.closest('[role="tabpanel"]');
  activate(document.getElementById(panel.getAttribute('aria-labelledby')));
  dialog.close();
}
function showProposals(form, data) {
  selectedRows('Propostas de empréstimo', data.proposals, p =>
    (p.direction === 'incoming' ? 'RECEBIDA — pode ser aceita' : 'ENVIADA — aguardando a contraparte')
      + '\nID: ' + p.id + '\n' + JSON.stringify(p.terms, null, 2),
  [
    ['Aceitar proposta selecionada', p => {
      if (p.direction !== 'incoming') { message.textContent = 'A contraparte deve aceitar esta proposta enviada.'; return; }
      perform(form, pageRole === 'tomador' ? 'sign_submit_loan' : 'accept_proposal',
        {proposal_id: p.id, proposal_fingerprint: p.fingerprint});
    }],
    ['Descartar proposta enviada', p => {
      if (p.direction !== 'outgoing') { message.textContent = 'Somente o proponente pode descartar esta proposta.'; return; }
      perform(form, 'discard_proposal', {proposal_id: p.id, proposal_fingerprint: p.fingerprint});
    }],
  ]);
}
function formatCredentialExpiration(expiration) {
  if (expiration == null) return 'Sem expiração';
  const date = new Date(Date.UTC(2000, 0, 1) + Number(expiration) * 1000);
  return new Intl.DateTimeFormat('pt-BR', {dateStyle: 'short', timeStyle: 'long'}).format(date);
}
function credentialExpirationFromLocal(value) {
  if (!value) return '';
  const seconds = Math.floor((new Date(value).getTime() - Date.UTC(2000, 0, 1)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0 || seconds > 0xFFFFFFFF) {
    throw new Error('Selecione uma data e hora de expiração válidas para o XRPL.');
  }
  return String(seconds);
}
function paymentIntervalSeconds(value) {
  const match = /^(\d{2,}):([01]\d|2[0-3]):([0-5]\d)$/.exec(String(value || '').trim());
  if (!match) throw new Error('Use DD:HH:MM, com horas de 00 a 23 e minutos de 00 a 59.');
  const parts = match.slice(1).map(Number);
  const seconds = parts[0] * 86400 + parts[1] * 3600 + parts[2] * 60;
  if (parts.some(value => !Number.isSafeInteger(value) || value < 0)
      || !Number.isSafeInteger(seconds) || seconds < 1 || seconds > 0xFFFFFFFF) {
    throw new Error('Informe um intervalo maior que zero e dentro do limite do protocolo.');
  }
  return String(seconds);
}
function displayResult(form, operation, data) {
  if (operation === 'list_requests') {
    showRequests(form, data.requests);
  } else if (operation === 'pending_credentials') {
    selectedRows('Credenciais pendentes', data.credentials, c =>
      'Emissor: ' + c.issuer + '\nTipo: ' + c.credential_type + '\nConta: ' + c.subject
        + '\nExpiração: ' + formatCredentialExpiration(c.expiration),
    [['Aceitar credencial', c => perform(form, 'accept_credential', {credential_id: c.id})],
     ['Baixar VC cifrada', c => perform(form, 'download_vc', {credential_id: c.id})]]);
  } else if (operation === 'active_credentials') {
    selectedRows('Credenciais aceitas', data.credentials, c =>
      'Emissor: ' + c.issuer + '\nTipo: ' + c.credential_type + '\nURI: ' + (c.uri || 'Não informada')
        + '\nExpiração: ' + formatCredentialExpiration(c.expiration),
      [['Baixar VC cifrada', c => perform(form, 'download_vc', {credential_id: c.id})]]);
  } else if (operation === 'list_presentations') {
    selectedRows('Verificações recebidas', data.presentations, p => {
      const v = p.verification;
      let text = 'Apresentação: ' + p.id + '\nTitular: ' + p.holder + '\nRecebida: ' + p.received_at + '\nSituação: ' + p.status;
      if (v && v.status === 'valid') {
        text += '\nEmissor: ' + v.issuer + '\nTipo: ' + v.credential_type + '\nClasse de risco: ' + v.risk_class
          + '\nLimite recomendado: ' + v.recommended_limit.value + ' ' + v.recommended_limit.currency
          + '\nPrazo máximo: ' + v.max_term_days + ' dias\nVálida até: ' + v.valid_until + '\nVerificada: ' + v.verified_at;
      } else if (v) text += '\nMotivo: ' + v.reason;
      return text;
    }, [['Verificar apresentação selecionada', p => {
      if (p.status !== 'received') { message.textContent = 'Esta apresentação já foi verificada.'; return; }
      perform(form, 'verify_presentation', {...Object.fromEntries(new FormData(form)), presentation_id: p.id});
    }]]);
  } else if (operation === 'list_proposals') {
    showProposals(form, data);
  } else if (operation === 'consult_logs') {
    form.querySelector('[data-log-content]').textContent = data.entries.length
      ? data.entries.map(entry => JSON.stringify(entry, null, 2)).join('\n\n') : 'Nenhum registro nesta origem.';
    dialog.close();
  } else {
    message.textContent = operation.startsWith('consult_') || operation.endsWith('_credentials') ? 'Consulta concluída.' : 'Operação concluída.';
    resultView.textContent = JSON.stringify(data, null, 2);
    if (['download_vp', 'download_did', 'download_vc'].includes(operation)) downloadDocument(data);
    for (const item of data.downloads || []) {
      const download = element('button', 'Baixar ' + item.filename, 'button'); download.type = 'button';
      download.addEventListener('click', () => downloadDocument(item)); dialogContent.append(download);
    }
    if (operation === 'issue_credential') {
      const requestForm = document.querySelector('[name="request_id"]').form;
      ['request_id', 'request_subject', 'request_role', 'request_type'].forEach(name => { requestForm.elements.namedItem(name).value = ''; });
    }
  }
}
async function perform(form, operation, values, confirmed = false) {
  if (busy) return;
  const readOnly = operation.startsWith('consult_') || operation.startsWith('list_')
    || ['pending_credentials', 'active_credentials'].includes(operation);
  if (!readOnly && !confirmed) {
    const label = form.querySelector(`[data-operation="${operation}"]`)?.textContent.trim() || operation;
    if (!await confirmOperation('Confirmar operação', 'Confirmar esta operação: ' + label + '?')) return;
  }
  if (busy) return;
  busy = true;
  document.querySelectorAll('button[type="submit"]').forEach(item => { item.disabled = true; });
  showDialog('Operação', 'Processando. Aguarde a conclusão antes de repetir.');
  try {
    const response = await fetch(prefix + '/' + form.dataset.role + '/' + operation, {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-Pistis-Request': '1'},
      body: JSON.stringify(values),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Falha ao executar a operação.');
    displayResult(form, operation, data.result);
    if (operation === 'save_rules') {
      await refreshContext();
      renderPolicyEditor(document.querySelector('[data-policy-editor]'));
    }
  } catch (error) {
    message.textContent = error.message;
  } finally {
    busy = false;
    document.querySelectorAll('button[type="submit"]').forEach(item => { item.disabled = false; });
    await refreshContext();
  }
}
document.getElementById('refresh-context')?.addEventListener('click', refreshContext);
document.querySelectorAll('[name="subject_role"], [name="issuer"]').forEach(input => {
  input.addEventListener('change', () => fillForms(input.form));
});
async function submitOperation(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (busy) return;
  const button = event.submitter;
  const operation = button?.dataset.operation;
  if (!operation) return;
  if (operation === 'prepare_loan' && !form.classList.contains('creating-proposal')) {
    form.classList.add('creating-proposal');
    button.textContent = 'Preparar e assinar proposta';
    return;
  }
  const values = Object.fromEntries(new FormData(form));
  try {
    for (const [key, value] of Object.entries(values)) {
      if (value instanceof File) {
        if (value.size > 262144) throw new Error('Cada documento deve ter no máximo 256 KiB.');
        values[key] = value.size ? await value.text() : '';
      }
    }
  } catch (error) { showDialog('Upload inválido', error.message); return; }
  if (operation === 'prepare_loan') {
    try {
      values.payment_interval = paymentIntervalSeconds(values.payment_interval);
    } catch (error) {
      showDialog('Intervalo inválido', error.message);
      return;
    }
  }
  if (operation === 'issue_credential') {
    try {
      values.expiration = credentialExpirationFromLocal(values.expiration);
    } catch (error) {
      showDialog('Expiração inválida', error.message);
      return;
    }
  }
  if (operation === 'save_rules') {
    if (!context) return;
    values.rules = JSON.stringify(editedRules());
  }
  if (['create_depositante_domain', 'create_tomador_domain'].includes(operation)) {
    if (!await refreshContext()) return;
    const role = operation === 'create_depositante_domain' ? 'depositante' : 'tomador';
    selectedRows('Regras do domínio de ' + (role === 'depositante' ? 'Depositantes' : 'Tomadores'),
      context.policies[role] || [], pair => 'Emissor: ' + pair.issuer + '\nTipo: ' + pair.credential_type,
      [['Criar domínio com as regras selecionadas', selected => perform(form, operation,
        {...values, selected_credentials: JSON.stringify(selected)}, true)]], true);
    return;
  }
  await perform(form, operation, values, form.hasAttribute('data-did-modal'));
}
document.querySelectorAll('form[data-role]').forEach(form => form.addEventListener('submit', submitOperation));
document.querySelectorAll('[data-did-start]').forEach(button => {
  button.addEventListener('click', () => openDidOperation(button.dataset.didStart));
});
if (pageRole) refreshContext();
window.addEventListener('focus', () => { if (pageRole && !busy && !dialog.open && !confirmationDialog.open) refreshContext(); });
