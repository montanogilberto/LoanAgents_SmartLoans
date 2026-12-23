"""What the company agent can do, one file each. The order here is the order in the prompt."""
from agents.whatsapp_reservations.features import (
    business_info, client_qr, faqs, handoff, machines, opening_hours, payments, promotions, registration,
    reservations, reward_points,
)

FEATURES = tuple(module.FEATURE for module in (
    reservations, opening_hours, promotions, business_info, payments, faqs, reward_points, client_qr,
    registration, machines, handoff,
))

# The features with a section of their own ("## …"). The order differs from FEATURES only because it
# always did: changing it changes what the model reads, so it waits for a commit that measures it.
SECTIONS = tuple(module.FEATURE for module in (reservations, handoff, client_qr, registration))
