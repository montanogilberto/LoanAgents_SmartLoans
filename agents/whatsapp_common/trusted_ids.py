"""Ids the model never chooses."""
import inspect


def _use_trusted_ids(tool, args, tool_context):
    """company_id / branch_id always come from the route (the WhatsApp number
    the customer wrote to), never from the model: business data now includes
    the CLABE customers send money to, so a wrong id would show another
    company's account."""
    params = inspect.signature(tool.func).parameters
    for arg, state_key in (("company_id", "wa_company_id"), ("branch_id", "wa_branch_id")):
        if arg in params:
            args[arg] = tool_context.state.get(state_key)
    return None
