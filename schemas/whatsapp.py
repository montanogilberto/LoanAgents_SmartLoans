"""Request/response models: /support/whatsapp-reservations, /support/whatsapp-insights."""

from pydantic import BaseModel

from schemas.common import PendingAction


class WhatsAppReservationsRequest(BaseModel):
    companyId: int
    companyName: str | None = None
    # The WhatsApp number the customer wrote to belongs to one branch
    # (smartloans_backend dbo.whatsappChannels).
    branchId: int | None = None
    branchName: str | None = None
    phone: str
    message: str
    customerName: str | None = None
    recentReservation: dict | None = None
    # The Click-to-WhatsApp ad that opened the chat ({headline, body,
    # sourceType}); only on the first message after the click.
    adReferral: dict | None = None
    # A location pin the customer shared in THIS message: {name, address} only —
    # the backend keeps the coordinates and attaches them itself.
    sharedLocation: dict | None = None
    # Whether the sender is a client of this company, checked by the backend by
    # phone: {"status": found|not_found|ambiguous|unavailable, "firstName"}.
    client: dict | None = None
    # What the team wrote to this customer since the agent's last reply (POS or
    # WhatsApp Business app, last 24 h): [{"text", "atUtc"}]. The agent never
    # sees those messages otherwise.
    staffMessages: list | None = None


class WhatsAppReservationsResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None
    # What the customer wants (agents/whatsapp_topic TOPICS); None when the
    # classifier failed or timed out. The backend stores it on the inbound
    # message for the POS "Lo que más preguntan" counts.
    topic: str | None = None
    # Where the chat stands after this reply, for the POS "Agente WhatsApp"
    # dashboard (the backend logs this whole response): a chat whose last
    # stage isn't "closed" or "handoff" didn't finalize. Computed here from
    # the reply text and the action — never chosen by the model.
    conversationStage: str = "open"
    # The customer's answer to "¿Te funcionó la respuesta?" ("yes"/"no"),
    # only on the turn that answers it.
    feedback: str | None = None
    # How the customer took the previous reply, for the dashboard: what they
    # said or did, not whether a feedback question was shown.
    #   explicit_positive / explicit_negative: answered "¿Te funcionó?" (1/2)
    #   implicit_positive: shows the previous ANSWER served — says what they'll
    #   do ("en un rato paso") or that they understood. A bare "gracias" or a
    #   goodbye is politeness: None. Also "no me sirve" → explicit_negative
    #   escalated: handed to a person this turn
    # None while the conversation just continues. A chat whose last outcome
    # is None (they stopped answering) is unresolved — never a success.
    outcome: str | None = None
    # Which agent answered: "company" (clients and everyday questions) or
    # "campaign" (non-clients writing about the campaign). Chosen by the route.
    route: str = "company"
    # Joins this reply with its trace line (modules/whatsapp_trace.py). The backend may ignore it.
    turnId: str | None = None


class WhatsAppInsightsTopicCount(BaseModel):
    topic: str
    count: int


class WhatsAppInsightsRequest(BaseModel):
    companyId: int
    startDate: str
    endDate: str
    topicCounts: list[WhatsAppInsightsTopicCount] = []
    # Customer messages of the period, newest first, phones/emails already
    # stripped by smartloans_backend (modules/whatsappChatMessages).
    messages: list[str]


class WhatsAppCommonDoubt(BaseModel):
    question: str
    count: int = 0
    suggestion: str = ""


class WhatsAppInsightsResponse(BaseModel):
    summary: str = ""
    commonDoubts: list[WhatsAppCommonDoubt] = []
    unmetNeeds: list[str] = []
    messagesAnalyzed: int = 0


class WhatsAppReferenceRequest(BaseModel):
    companyId: int
    referenceId: int
    firstName: str = ""
    applicantName: str
    message: str


class WhatsAppReferenceResponse(BaseModel):
    # KNOWS (+ relationship) | DOES_NOT_KNOW | OPTED_OUT | REFUSED: final, the backend stores it and thanks them.
    # PENDING: send reply. OTHER_TOPIC: not about this; the backend's normal WhatsApp flow answers.
    answer: str
    relationship: str | None = None
    reply: str = ""
