/* Mermaid 11.12.0 is vendored locally; sources come from docs/diagrams. */
const flowParts = [...document.querySelectorAll('.flow-part')].map(part => ({
  part, source: part.querySelector('.mermaid').textContent,
}));
let flowRendering = Promise.resolve();

for (const {part} of flowParts) {
  let zoom = 100;
  part.querySelectorAll('[data-zoom]').forEach(button => {
    button.addEventListener('click', () => {
      zoom = button.dataset.zoom === 'reset' ? 100 : Math.max(100, Math.min(500,
        zoom + (button.dataset.zoom === 'in' ? 50 : -50)));
      part.querySelector('.flow-canvas').style.width = zoom + '%';
      part.querySelector('[data-zoom="reset"]').textContent = zoom + '%';
    });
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
  flowRendering = flowRendering.then(renderFlow);
}
window.addEventListener('pistis:themechange', scheduleFlow);
scheduleFlow();
