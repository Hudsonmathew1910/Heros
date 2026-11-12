// Opening a terminal preview in its own tab sends that tab here, to
// /webcontainer/connect/<id> on Heros. This page links the new tab back to the terminal
// running in the CodeBmax tab, through StackBlitz, as the WebContainers library requires.
import { setupConnect } from '../vendor/webcontainer-api-1.6.4/esm/connect.js';

try {
  setupConnect({ editorOrigin: 'https://stackblitz.com' });
} catch (error) {
  document.getElementById('message').textContent = 'Open this preview from the CodeBmax tab where its terminal is running.';
}
