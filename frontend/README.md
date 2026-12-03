# DevOps AI Web Dashboard (`frontend/`)

React + TypeScript + Vite frontend foundation (Stage 9.4.2.1) for the AI-Assisted DevOps FastAPI backend.

## Prerequisites

- **Node.js / npm:** Verified on Node `v24.12.0` and npm `11.6.2`.
- **Backend API extras:** Installed in Python (`pip install -e ".[api]"`).
- **Dashboard account:** Ensure at least one user exists (e.g., `devops-ai api create-user --username admin --role admin`).

## Required Runtime CORS Configuration (Windows PowerShell)

By default, the FastAPI backend (`src/devops_ai/core/config.py`) only allows `http://127.0.0.1:3001` and `http://localhost:3001`. Because `require_trusted_origin` validates the browser `Origin` on `POST /api/v1/auth/login` and mutating requests, configure `API_CORS_ORIGINS` at runtime before starting the backend:

```powershell
# Terminal 1: Start FastAPI backend (single worker required)
$env:API_CORS_ORIGINS = '["http://localhost:5173","http://127.0.0.1:5173"]'
devops-ai api serve --host 127.0.0.1 --port 8000
```

## Development Server & Proxy

Vite explicitly binds `127.0.0.1:5173` (loopback-only) so both `http://localhost:5173` and `http://127.0.0.1:5173` resolve cleanly on Windows 11 dual-stack setups, and proxies relative `/api/*` requests directly to `http://127.0.0.1:8000` (keeping cookies and CSRF origin checks strictly same-origin).

```powershell
# Terminal 2: Start Vite frontend dev server
Set-Location C:\ai-assisted-devops\frontend
npm install
npm run dev
```

## Security & Logout Failure Behavior

- Session cookies (`devops_ai_session`) are `HttpOnly` and managed strictly by the FastAPI backend; CSRF tokens are stored only in React memory (`useRef`), never in `localStorage` or `sessionStorage`.
- Clicking **Sign out** sends `POST /api/v1/auth/logout` with `X-CSRF-Token`. In-memory authentication and CSRF state are always cleared inside `finally` even if the logout request fails (never retaining tokens for retry). If the server returns a non-`401` error or is unreachable during logout, the login screen displays a non-sensitive notice informing the user that local state was cleared while server-side cookie revocation could not be confirmed.

## Verification Commands

```powershell
Set-Location C:\ai-assisted-devops\frontend
npm run typecheck
npm run lint
npm test
npm run build
npm audit
```
