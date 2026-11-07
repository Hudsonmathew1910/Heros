// Reserved for the CodeBmax agent. For now it only opens and closes the panel.
// The agent will use the `app` methods listed in docs/CODEBMAX.md.
import { byId } from './ui.js';
import { preferences } from './storage.js';

const NARROW_SCREEN = 900;

export function setupAgentPanel(app) {
  const panel = byId('agentPanel');
  const toggle = byId('agentToggle');

  const setOpen = (open) => {
    panel.hidden = !open;
    toggle.setAttribute('aria-pressed', String(open));
    preferences.set('agentOpen', open);
    app.layoutEditor();
  };

  const saved = preferences.get('agentOpen', null);
  const initial = saved === null ? window.innerWidth > NARROW_SCREEN : saved === 'true';
  setOpen(initial);

  return { toggle: () => setOpen(panel.hidden) };
}
