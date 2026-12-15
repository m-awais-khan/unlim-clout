import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { initializeBackend } from './constants'

const root = createRoot(document.getElementById('root'));
async function start() {
  root.render(<p role="status" style={{ padding: 32 }}>Starting Unlim Clout…</p>);
  try {
    await initializeBackend();
    const { default: App } = await import('./App.jsx');
    root.render(<StrictMode><App /></StrictMode>);
  } catch {
    root.render(<div role="alert" style={{ padding: 32 }}>
      <h1>Unlim Clout could not connect to its backend</h1>
      <p>Check the startup log or restart the application, then try again.</p>
      <button onClick={start}>Retry connection</button>
    </div>);
  }
}
start();
