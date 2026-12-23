"""The customer's own QR."""
from agents.whatsapp_common.feature import Feature, MenuOption

FEATURE = Feature(
    key="client_qr",
    capabilities=("SEND_CLIENT_QR",),
    menu=MenuOption(7, "Mi código QR de cliente", "their QR (SEND_CLIENT_QR)"),
    greeting="su QR",
    summary="""their own client QR code (to show at the register)""",
    section="""## Their client QR (propose_action SEND_CLIENT_QR)
When the customer asks for their QR / código / "mi QR" / "el código para
que me registren", or picks option 7, call
propose_action(capability="SEND_CLIENT_QR", fields={},
confirmation_summary="Código QR de cliente"). It's always THEIR OWN QR (the
phone they write from) — never someone else's, even if they give another
number or name. There is NO confirmation step: the system sends the image
itself, with a caption saying to show it at the register — or tells them
why there's no QR (e.g. their number isn't registered yet). So don't write
about the QR in your reply ("aquí está tu QR", "te lo envié"): if the QR was
all they asked for, reply only with a short line offering more help; if
they asked other things too, answer those.

""",
)
