"""The questions the business answered in the POS."""
from agents.whatsapp_common.feature import Feature
from tools.backend_api import get_faqs

FEATURE = Feature(
    key="faqs",
    tools=(get_faqs,),
    facts="""- get_faqs(companyId, branchId): the business's questions and answers. For
  a general question, check get_business_info and get_faqs; answer only
  with what they say (you may rephrase).
""",
)
