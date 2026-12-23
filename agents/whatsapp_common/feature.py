"""One thing the agent can do, with everything the prompt says about it
(docs/whatsapp-agents-structure.md §3.3)."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    key: str
    summary: str = ""      # its line in "help them with"
    facts: str = ""        # its rules under "Business facts come only from tools"
    section: str = ""      # its own "## …" section, when it has one


def summary_lines(features) -> str:
    lines = [f.summary for f in features if f.summary]
    return "".join(f"- {line},\n" for line in lines[:-1]) + f"- {lines[-1]}.\n"
