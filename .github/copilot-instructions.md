# Project Architecture & Coding Standards

## Stack
- Backend: FastAPI in `/netpulse-mongoDB` (runs on `http://localhost:8000`).
- Frontend: React + Vite in `/react-UI` (runs on `http://localhost:5173`).

## Frontend Conventions
- Centralize API calls in `react-UI/src/api/` using `import.meta.env.VITE_API_BASE_URL`.
- Match request and response fields strictly to Pydantic models in `netpulse-mongoDB/app/models.py`.
- Use functional components, React hooks, and explicit loading/error states for API calls.
- Never hardcode `http://localhost:8000` inside UI components.
- Never commit `.env`; update `.env.example` for environment variables.
