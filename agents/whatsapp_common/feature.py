"""One thing the agent can do: what the prompt says about it, its tools, its actions and its menu option
(docs/whatsapp-agents-structure.md §3.3)."""
import textwrap
from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class MenuOption:
    number: int     # written down, never derived: "7" may answer a menu sent before a deploy
    label: str      # what the customer reads
    hint: str       # what the number means, for the model


@dataclass(frozen=True)
class Feature:
    key: str
    summary: str = ""      # its line in "help them with"
    facts: str = ""        # its rules under "Business facts come only from tools"
    section: str = ""      # its own "## …" section, when it has one
    greeting: str = ""     # its words in the greeting's "what you can help with"
    tools: tuple[Callable, ...] = ()       # read tools
    capabilities: tuple[str, ...] = ()     # what it may propose (retrieval/contracts.py)
    menu: MenuOption | None = None


def summary_lines(features) -> str:
    lines = [f.summary for f in features if f.summary]
    return "".join(f"- {line},\n" for line in lines[:-1]) + f"- {lines[-1]}.\n"


def menu_options(features) -> list[MenuOption]:
    return sorted((f.menu for f in features if f.menu), key=lambda option: option.number)


def wrap(start: str, items: Iterable[str], separator: str) -> str:
    """Prompt text: `start` and the items, never breaking a line inside an item. A "~" in the
    separator is a space that stays with the item after it."""
    text = start + separator.replace("~", "\0").join(item.replace(" ", "\0") for item in items)
    return textwrap.fill(text, width=76, initial_indent="  ", subsequent_indent="  ",
                         break_long_words=False, break_on_hyphens=False).replace("\0", " ")
