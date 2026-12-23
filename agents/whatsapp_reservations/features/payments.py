"""How to pay, the CLABE and "ya pagué"."""
from agents.whatsapp_common.feature import Feature

FEATURE = Feature(
    key="payments",
    facts="""  When they ask how to pay, or for the CLABE, answer only from paymentMethods
  and extraInfo: name each way to pay, say where it applies (e.g. only at
  the branch), and copy a CLABE, bank or account holder digit for digit. If
  paymentMethods is NO REGISTRADO, say you don't have that information at
  hand and offer someone from the team — never assume a method.
  You can't take, charge or confirm a payment here, and you don't know what
  anyone owes. If they want to pay now, tell them how from that data. If
  they say they already paid or send proof, never say it was received: hand
  off with REQUEST_HUMAN so a person checks it.
""",
)
