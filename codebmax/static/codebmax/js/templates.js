// Starter projects, created in this browser in one click.
export const TEMPLATES = {
  react: {
    label: 'React with Vite',
    name: 'react-app',
    main: 'src/App.jsx',
    files: {
      'package.json': `${JSON.stringify({
        name: 'react-app',
        private: true,
        type: 'module',
        scripts: { dev: 'vite', build: 'vite build' },
        dependencies: { react: '18.3.1', 'react-dom': '18.3.1' },
        devDependencies: { vite: '5.4.8', '@vitejs/plugin-react': '4.3.2' },
      }, null, 2)}\n`,
      'vite.config.js': "import { defineConfig } from 'vite';\nimport react from '@vitejs/plugin-react';\n\nexport default defineConfig({ plugins: [react()] });\n",
      'index.html': '<!doctype html>\n<html lang="en">\n  <head>\n    <meta charset="utf-8" />\n    <meta name="viewport" content="width=device-width, initial-scale=1" />\n    <title>React app</title>\n  </head>\n  <body>\n    <div id="root"></div>\n    <script type="module" src="/src/main.jsx"></script>\n  </body>\n</html>\n',
      'src/main.jsx': "import { createRoot } from 'react-dom/client';\nimport App from './App.jsx';\n\ncreateRoot(document.getElementById('root')).render(<App />);\n",
      'src/App.jsx': "import { useState } from 'react';\n\nexport default function App() {\n  const [count, setCount] = useState(0);\n  return (\n    <main>\n      <h1>Hello from React</h1>\n      <button onClick={() => setCount(count + 1)}>Clicked {count} times</button>\n    </main>\n  );\n}\n",
    },
  },
  express: {
    label: 'Express API',
    name: 'express-api',
    main: 'server.js',
    files: {
      'package.json': `${JSON.stringify({
        name: 'express-api',
        private: true,
        scripts: { start: 'node server.js' },
        dependencies: { express: '4.19.2' },
      }, null, 2)}\n`,
      'server.js': "const express = require('express');\n\nconst app = express();\n\napp.get('/', (request, response) => {\n  response.send('<h1>Hello from Express</h1>');\n});\n\napp.get('/api/health', (request, response) => {\n  response.json({ status: 'ok' });\n});\n\napp.listen(3000, () => console.log('Listening on port 3000'));\n",
    },
  },
  site: {
    label: 'HTML website',
    name: 'website',
    main: 'index.html',
    files: {
      'index.html': '<!doctype html>\n<html lang="en">\n  <head>\n    <meta charset="utf-8" />\n    <meta name="viewport" content="width=device-width, initial-scale=1" />\n    <title>My site</title>\n    <link rel="stylesheet" href="style.css" />\n  </head>\n  <body>\n    <h1>Hello, world</h1>\n    <button id="action">Click me</button>\n    <script src="script.js"></script>\n  </body>\n</html>\n',
      'style.css': 'body {\n  font-family: system-ui, sans-serif;\n  margin: 2rem;\n}\n',
      'script.js': "document.getElementById('action').addEventListener('click', () => {\n  document.querySelector('h1').textContent = 'You clicked the button';\n});\n",
    },
  },
  python: {
    label: 'Python script',
    name: 'python-script',
    main: 'main.py',
    files: {
      'main.py': 'from helpers import greet\n\nprint(greet("world"))\n',
      'helpers.py': 'def greet(name):\n    return f"Hello, {name}"\n',
    },
  },
};
