"""Help Video Agent definition."""
from google.adk.agents import Agent

from agents.help_video.prompt import INSTRUCTION

help_video_agent = Agent(
    name="help_video_agent",
    description=(
        "Picks the help video of the app that answers what the person asked, from "
        "the published list it receives, or none. No tools, never answers the person."
    ),
    model="gemini-2.5-flash",
    instruction=lambda _ctx: INSTRUCTION,
    output_key="help_video_result",
)
