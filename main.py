"""
SmartLoans AI Loan Agents — API entry point.

smartloans_backend (modules/loanChat.py) calls POST /negotiate whenever a
borrower or lender sends a message in a conversation with the AI agent
counterpart, and POST /contract once a conversation reaches 'accepted'
status. This service is otherwise fully independent from the backend — it
only talks to it over HTTP (see tools/backend_api.py).

This file only assembles the app: logging, metering middleware, CORS and router
registration. Endpoints live in routes_/, their models in schemas/ and the logic in
modules/ (docs/main-refactor-blueprint.md).

Run:
    uvicorn main:app --host 0.0.0.0 --port 8080
"""
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from collections_api import router as collections_router
from config.settings import PORT
from intake_api import router as intake_router
from metering import metering_middleware
from proof_documents_api import router as proof_documents_router
from routes_ import identity, loans, pos_catalog, pos_operations, pos_support, signup, transfers, whatsapp
from site_commercial.routes import router as site_router
from smart_score_api import router as smart_score_router
from voice.aval_bridge import router as aval_voice_router
from voice.collections_bridge import router as collections_voice_router
from voice.twilio_bridge import router as voice_router

# Without a handler only WARNING+ reached the Azure log (Python's last-resort handler), so the
# voice calls' "[aval] call finished {...}" summary never showed (2026-11-28). INFO for our voice
# bridges only: library INFO (httpx URLs, ADK requests) can carry keys or conversation text.
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("voice").setLevel(logging.INFO)

app = FastAPI(title="LoanAgents SmartLoans")

# Bills each agent run's real token usage to the request's company (see metering.py).
app.middleware("http")(metering_middleware)

# --------------------------------------------------
# CORS configuration
# --------------------------------------------------
# /negotiate and /contract are called server-to-server by smartloans_backend,
# which needs no CORS. /extract-id-fields is different: the Ionic app calls it
# straight from the WebView, whose origin is https://localhost on Android and
# capacitor://localhost on iOS. Without this the browser blocks the preflight
# and the call fails as "TypeError: Failed to fetch" before it ever leaves the
# device. Mirrors the origin list in smartloans_backend/main.py.
origins = [
    # Local development / Capacitor WebView
    "http://localhost",
    "https://localhost",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://localhost:8100",
    "http://localhost:5173",
    "capacitor://localhost",
    "ionic://localhost",

    # Azure Static Web Apps / Production
    "https://wonderful-island-0e351d910.5.azurestaticapps.net",
    "https://delightful-river-039129e0f.5.azurestaticapps.net",
    "https://mango-smoke-0323ed91e.3.azurestaticapps.net",
    "https://proud-grass-09761cb1e.1.azurestaticapps.net",
    "https://ashy-ground-041405f1e.7.azurestaticapps.net",
    # SmartLoans site (signup service finder)
    "https://orange-sand-02bfe2210.7.azurestaticapps.net",

    # Custom domain
    "https://www.rpmtoolsmx.com",

    # GMO Ecosystem website ("Ask the Factory", visits, leads — intake_api.py,
    # site_commercial/) and its local dev server
    "https://www.gmoecosystem.com",
    "https://gmoecosystem.com",
    "https://kind-coast-035f5401e.5.azurestaticapps.net",
    "http://localhost:8080",

    # Backend API (server-to-server)
    "https://smartloansbackend.azurewebsites.net",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# GMO Ecosystem website: Business Intake chat + visit counter, AI token allowance,
# leads and lead follow-up (see intake_api.py and site_commercial/).
app.include_router(intake_router)
app.include_router(site_router)
# Live phone calls: Twilio Media Streams <-> Gemini Live (voice/twilio_bridge.py).
app.include_router(voice_router)
# Loan collections: each refuses everything until its own secret is set.
app.include_router(collections_voice_router)
app.include_router(collections_router)
# Calls to a proposed aval: off until AVAL_CALL_SECRET is set.
app.include_router(aval_voice_router)
# Comprobante de domicilio / nómina vs INE. Same rule: off until enabled.
app.include_router(proof_documents_router)
# smartScore (payment capacity, shadow mode). Same rule: off until enabled.
app.include_router(smart_score_router)
# Endpoints moved out of this file (docs/main-refactor-blueprint.md), in their original order.
app.include_router(loans.router)
app.include_router(identity.router)
app.include_router(transfers.router)
app.include_router(pos_operations.router)
app.include_router(pos_catalog.router)
app.include_router(pos_support.router)
app.include_router(whatsapp.router)
app.include_router(signup.router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)
