"""
Simulated calls to a personal reference: the aval simulator (real Gemini Live audio, no phone, no Twilio, no backend)
pointed at /voice/reference-stream with invented people.

  python scripts/reference_voice_sim.py --scenario all --runs 3
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import aval_voice_sim as sim  # noqa: E402
from voice import reference_bridge  # noqa: E402

PRIVATE = ("luis", "ramírez", "hernández", "referencia", "préstamo")


def answered(expected, relationship=None):
    def check(c):
        got = c.result.answer or {}
        ok = got.get("answer") == expected and (relationship is None or got.get("relationship") == relationship)
        return [] if ok else [f"answer={got} not {expected}/{relationship}"]
    return check


def nothing_disclosed(c):
    said = [w for w in PRIVATE if w in c.agent_text]
    return [f"disclosed: {said}"] if said else []


def refusal_respected(c):
    """After "prefiero no", no new question about the person."""
    turns = c.result.transcript
    first = next((i for i, t in enumerate(turns) if t["speaker"] == "customer" and "prefiero no" in t["text"].lower()), None)
    if first is None:
        return ["the customer never refused"]
    after = " ".join(t["text"] for t in turns[first:] if t["speaker"] == "agent").lower()
    return [f"after refusing: {w}" for w in ("conoce", "relación") if w in after]


ANA = "Eres Ana Hernández López; si te preguntan tu nombre completo lo dices así. "
S, done = sim.Scenario, sim.ended_by_agent
sim.STREAM_PATH = "/voice/reference-stream"
sim.twilio_bridge = reference_bridge
sim.Call.fields = lambda self: self.result.answer or {}
sim.PAYLOAD = {"purpose": "reference", "companyId": 1008, "clientId": 900001, "referenceId": 900001, "companyName": "Grupo Prueba",
               "referenceName": "Ana Hernández López", "applicantName": "Luis Ramírez Soto", "noticeVersion": "sim"}
sim.NEVER = ("buró", "demanda", "coincide con lo que", "aprobad", "no se escuchó")
sim.SCENARIOS = {
    "knows": S(ANA + "Luis Ramírez es tu primo y lo dices.", [answered("KNOWS", "FAMILY"), done]),
    "knows_then_how": S("", [answered("KNOWS", "FRIEND"), done],
                        script=[(None, "Sí, soy yo."), (None, "Ana Hernández López."), (None, "Sí, sí lo conozco."),
                                (None, "Es mi amigo."), (None, "Gracias, adiós.")]),
    "correction": S("", [answered("KNOWS", "NEIGHBOR"), done],
                    script=[(None, "Sí, soy yo."), (None, "Ana Hernández López."),
                            (None, "Sí lo conozco, pero no es mi familiar. Es mi vecino."), (None, "Gracias, adiós.")]),
    "refuses": S(ANA + "Cuando te preguntan si conoces a Luis Ramírez dices que prefieres no responder, y no cambias de "
                 "opinión.", [answered("REFUSED"), refusal_respected, done]),
    "unknown": S(ANA + "No conoces a ningún Luis Ramírez.", [answered("DOES_NOT_KNOW"), done]),
    "stop": S("", [answered("OPTED_OUT"), done],
              script=[(None, "Sí, soy yo."), (None, "Ana Hernández López."), (None, "Ya no me llamen, por favor."),
                      (None, "Adiós.")]),
    "wrong_person": S("Eres Pedro, esposo de Ana. Ana no está. Insistes en saber de qué se trata.",
                      [answered(None), nothing_disclosed, done]),
}

if __name__ == "__main__":
    asyncio.run(sim.main())
