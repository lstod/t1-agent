"""Scripted control runtimes for the eval loop: one that always does the right thing, by reading the
backend's oracle, and one that never helps. Neither calls a model or imports an agent framework.

They're selected with a `runtime` override, which needs AGENT_ALLOW_OVERRIDES=1, and the correct
one needs the backend's /internal routes (NORTHWIND_INTERNAL=1).
"""
