/* Mermaid 11.12.0 is vendored locally; sources come from docs/diagrams. */
const flowParts = [...document.querySelectorAll('.flow-part')].map(part => ({
  part, source: part.querySelector('.mermaid').textContent,
}));
let flowRendering = Promise.resolve();
const flowDialog = document.getElementById('flow-dialog');
let expandedPart = null;
let expandedRender = 0;

function centerExpandedFlow() {
  requestAnimationFrame(() => {
    const viewport = flowDialog.querySelector('.flow-viewport');
    viewport.scrollLeft = Math.max(0, (viewport.scrollWidth - viewport.clientWidth) / 2);
  });
}

function bindZoom(container, minimum = 100, step = 50, initial = 100) {
  let zoom = initial;
  const apply = () => {
    container.querySelector('.flow-canvas').style.width = zoom + '%';
    container.querySelector('[data-zoom="reset"]').textContent = zoom + '%';
    if (container === flowDialog) centerExpandedFlow();
  };
  container.querySelectorAll('[data-zoom]').forEach(button => {
    button.addEventListener('click', () => {
      zoom = button.dataset.zoom === 'reset' ? initial : Math.max(minimum, Math.min(500,
        zoom + (button.dataset.zoom === 'in' ? step : -step)));
      apply();
    });
  });
  return () => { zoom = initial; apply(); };
}
const resetExpandedZoom = bindZoom(flowDialog, 25, 25, 50);
document.getElementById('close-flow-dialog').addEventListener('click', () => flowDialog.close());
flowDialog.addEventListener('close', () => {
  expandedPart = null;
  flowDialog.querySelector('.flow-canvas').replaceChildren();
});

async function renderExpandedFlow() {
  const selected = expandedPart;
  if (!selected || !flowDialog.open) return;
  const status = flowDialog.querySelector('.flow-status');
  status.hidden = false;
  status.textContent = 'Carregando diagrama…';
  try {
    const {svg} = await mermaid.render('expanded-flow-' + (++expandedRender), selected.source);
    if (expandedPart !== selected || !flowDialog.open) return;
    const canvas = flowDialog.querySelector('.flow-canvas');
    canvas.innerHTML = svg;
    const diagram = canvas.querySelector('svg');
    diagram.style.width = '100%';
    diagram.style.height = 'auto';
    diagram.style.maxWidth = 'none';
    diagram.setAttribute('role', 'img');
    diagram.setAttribute('aria-label', selected.part.querySelector('h2').textContent);
    status.hidden = true;
    centerExpandedFlow();
  } catch (error) {
    status.textContent = 'Não foi possível exibir o diagrama. Feche e tente novamente.';
    console.error('Falha ao ampliar o fluxo:', error);
  }
}
function openFlowPart(selected) {
  expandedPart = selected;
  document.getElementById('flow-dialog-title').textContent = selected.part.querySelector('h2').textContent;
  flowDialog.querySelector('.flow-canvas').replaceChildren();
  resetExpandedZoom();
  if (!flowDialog.open) flowDialog.showModal();
  flowRendering = flowRendering.then(renderExpandedFlow);
}

for (const selected of flowParts) {
  const {part} = selected;
  bindZoom(part);
  part.addEventListener('click', event => {
    if (event.target.closest('button, a') || window.getSelection()?.toString()) return;
    openFlowPart(selected);
  });
  part.addEventListener('keydown', event => {
    if (event.target !== part || !['Enter', ' '].includes(event.key)) return;
    event.preventDefault();
    openFlowPart(selected);
  });
}

async function renderFlow() {
  const theme = document.documentElement.dataset.theme;
  try {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: theme === 'dark' ? 'dark' : 'neutral',
      fontFamily: 'system-ui, sans-serif',
      sequence: {useMaxWidth: false, wrap: true, actorMargin: 25, width: 130},
    });
    for (const {part, source} of flowParts) {
      const {svg} = await mermaid.render('diagram-' + part.getAttribute('aria-labelledby'), source);
      const canvas = part.querySelector('.flow-canvas');
      // Only Mermaid's strict-mode output from the fixed local sources is inserted.
      canvas.innerHTML = svg;
      const diagram = canvas.querySelector('svg');
      diagram.style.width = '100%';
      diagram.style.height = 'auto';
      diagram.style.maxWidth = 'none';
      diagram.setAttribute('role', 'img');
      diagram.setAttribute('aria-label', part.querySelector('h2').textContent);
      part.querySelector('.flow-status').hidden = true;
      part.dataset.rendered = 'true';
      part.dataset.theme = theme;
    }
  } catch (error) {
    document.querySelectorAll('.flow-part:not([data-rendered]) .flow-status').forEach(status => {
      status.textContent = 'Não foi possível exibir o diagrama. Recarregue a página.';
    });
    console.error('Falha ao renderizar o fluxo:', error);
  }
}
function scheduleFlow() {
  flowRendering = flowRendering.then(renderFlow).then(renderExpandedFlow);
}
window.addEventListener('pistis:themechange', scheduleFlow);
scheduleFlow();
