"""Runs a blocking tool in a worker thread.

The tools in tools/backend_api.py are synchronous HTTP calls. ADK starts all the calls
the model asks for in one turn together, but a synchronous one holds the event loop, so
they end up running one after another and every other request waits too.
"""
import asyncio
import functools


def threaded(func):
    """`func` as an async tool. Its name, docstring and signature (what the model sees) don't change."""
    @functools.wraps(func)
    async def run(*args, **kwargs):
        return await asyncio.to_thread(func, *args, **kwargs)
    return run
