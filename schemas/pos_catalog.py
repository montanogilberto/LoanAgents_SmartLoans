"""Request/response models: /expenses/extract-ticket, /products/extract-label, /products/web-lookup."""
from pydantic import BaseModel

from schemas.common import RecordMatch


class ExtractTicketRequest(BaseModel):
    ticketUrl: str | None = None
    ticketBase64: str | None = None
    # When given, the merchant and each line are matched against this
    # company's existing suppliers/products (suggestions only).
    companyId: int | None = None


class TicketLineItemOut(BaseModel):
    code: str = ""             # store item code printed with the line ("" if none)
    name: str = ""             # description without that code
    quantity: float = 1.0
    unitPrice: float = 0.0
    lineTotal: float = 0.0     # printed amount, before the promotion
    discount: float = 0.0      # promotion folded in from the line below (positive)
    needsReview: bool = False
    productMatch: RecordMatch = RecordMatch()


class ProposalCandidate(BaseModel):
    id: int | None = None
    name: str = ""
    score: float = 0.0


class ProposalSupplier(BaseModel):
    # use: register against the matched supplier. create: register a new one named `name`.
    # choose: the person must pick (ambiguous / unavailable) — never auto-selected.
    action: str = "choose"
    supplierId: int | None = None
    name: str = ""
    candidates: list[ProposalCandidate] = []


class ProposalLine(BaseModel):
    index: int = 0
    ticketName: str = ""
    code: str = ""             # item code read off the ticket; saved as the new product's barCode
    quantity: float = 1.0
    unitCost: float = 0.0      # purchase cost PER UNIT, after the promotion
    lineTotal: float = 0.0     # net: printed amount − discount
    discount: float = 0.0
    action: str = "choose"     # use | create | choose
    productId: int | None = None
    name: str = ""
    candidates: list[ProposalCandidate] = []
    needsReview: bool = False
    # Presentation read off the ticket text ("45/500ML" → 45, 500, "ml"); quantity and
    # unitCost above stay per pack. 1 / 0.0 / "" when the text does not say.
    unitsPerPack: int = 1
    netContent: float = 0.0
    unitOfMeasure: str = ""


class TicketProposal(BaseModel):
    supplier: ProposalSupplier = ProposalSupplier()
    lines: list[ProposalLine] = []
    paymentMethod: str = ""
    paymentDate: str = ""
    ticketTotal: float = 0.0


class TicketVerdict(BaseModel):
    ready: bool = False
    reasons: list[str] = []


class ExtractTicketResponse(BaseModel):
    isPurchaseTicket: bool = False
    confidence: float = 0.0
    merchantName: str = ""
    merchantRfc: str = ""
    ticketNumber: str = ""
    ticketDate: str = ""              # ISO YYYY-MM-DD, "" when unreadable/invalid
    currency: str = "MXN"
    subtotal: float = 0.0
    tax: float = 0.0
    total: float = 0.0
    # Pre-selects the form's "Método de Pago": exactly "Efectivo", "Tarjeta" or
    # "Transferencia" (the dropdown/ledger values), or "" when the ticket shows
    # none or a type the form lacks (cheque). paymentType keeps credit vs. debit.
    paymentMethod: str = ""
    paymentType: str = "NO_VISIBLE"   # raw enum from the agent
    paymentTypeRaw: str = ""          # payment wording exactly as printed
    cardLast4: str = ""
    supplierMatch: RecordMatch = RecordMatch()
    lineItems: list[TicketLineItemOut] = []
    unreadableFields: list[str] = []
    notes: list[str] = []
    # Server-side checks (agents/ticket_extraction/reconcile.py).
    itemsTotal: float = 0.0
    totalMatchesItems: bool | None = None
    issues: list[str] = []
    needsReview: bool = True
    # The operation to register, decided here (agents/ticket_extraction/proposal.py):
    # the POS only displays it and applies the person's edits.
    proposal: TicketProposal | None = None
    verdict: TicketVerdict | None = None


class ProductPhoto(BaseModel):
    url: str | None = None
    base64: str | None = None


class ExtractProductLabelRequest(BaseModel):
    # 1-3 photos of the same product (front label, back label with barcode...).
    photos: list[ProductPhoto]
    # When given, the result is checked against this company's products so the
    # form can warn "ya existe" instead of creating a duplicate.
    companyId: int | None = None


class ExtractProductLabelResponse(BaseModel):
    isProduct: bool = False
    confidence: float = 0.0
    brand: str = ""
    productName: str = ""
    variant: str = ""
    # brand + product + variant + net content, ready for the form's "Nombre".
    suggestedName: str = ""
    description: str = ""
    barCode: str = ""              # only when it passed the GTIN check digit
    netContent: float = 0.0
    unitOfMeasure: str = ""        # g | kg | ml | L | pz, "" when not read
    netContentRaw: str = ""
    expirationDate: str = ""       # ISO YYYY-MM-DD, "" when not legible
    expirationRaw: str = ""
    lotNumber: str = ""
    manufacturer: str = ""
    unreadableFields: list[str] = []
    notes: list[str] = []
    issues: list[str] = []         # Spanish, for the person reviewing
    needsReview: bool = True
    # Same barcode already registered (status MATCHED, matchedBy "barCode"),
    # or a likely same product by name (MATCHED/AMBIGUOUS, matchedBy "name").
    existingProduct: RecordMatch = RecordMatch()
    matchedBy: str = ""            # "barCode" | "name" | ""


class ProductWebLookupRequest(BaseModel):
    # One ticket line: the store, its item code and the description as printed.
    merchantName: str = ""
    code: str = ""
    ticketName: str = ""
    # When given, the result is matched against this company's products so the
    # app can offer the existing one instead of creating a duplicate.
    companyId: int | None = None
    # Where the buyer is: sources and the price are looked up for this country /
    # currency. Mexico is the default; other countries just send theirs.
    country: str = "MX"
    currency: str = "MXN"


class WebSource(BaseModel):
    title: str = ""
    url: str = ""


class ProductWebLookupResponse(BaseModel):
    found: bool = False
    # True only when the model confirmed the code AND the search returned sources.
    verified: bool = False
    codeConfirmed: bool = False
    fullName: str = ""
    suggestedName: str = ""      # brand + product + variant + size of ONE piece
    brand: str = ""
    productName: str = ""
    variant: str = ""
    # Generic kind in Spanish ("Detergente"): the app files the product under the
    # subcategory of that name (created under Productos if missing, on confirm).
    productType: str = ""
    description: str = ""
    netContent: float = 0.0      # per piece
    unitOfMeasure: str = ""      # g | kg | ml | L | pz | ""
    unitsPerPack: int = 1
    price: float = 0.0           # in `currency`; reference only, 0 when none
    currency: str = "MXN"
    sources: list[WebSource] = []
    existingProduct: RecordMatch = RecordMatch()
    issues: list[str] = []
    needsReview: bool = True
