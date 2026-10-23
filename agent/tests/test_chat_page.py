"""chat/index.html and chat/nginx.conf, read as files: the page handles exactly the agent's
event types, never builds markup from strings, and hard-codes no cost, model id, host or
override; the proxy keeps /internal to exact routes and streams the message route unbuffered.
Rendering and wiring are checked by hand (see the chat page section of the README)."""

from __future__ import annotations

import importlib.util
import json
import re

import pytest

from agent.runtime import EVENT_TYPES
from agent.tests.conftest import ROOT

PAGE = (ROOT / "chat" / "index.html").read_text()
NGINX = (ROOT / "chat" / "nginx.conf").read_text()
HANDLED_EVENTS = re.compile(r"^\s*const HANDLED_EVENTS = (\[.*\]);\s*$", re.M)


def model_id_pattern() -> re.Pattern:
    spec = importlib.util.spec_from_file_location("check_no_config_in_code", ROOT / "scripts" / "check_no_config_in_code.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.MODEL_ID


def location_block(pattern: str) -> str:
    """The body of the one nginx location whose header line matches pattern."""
    lines = NGINX.splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r"\s*location\b", line) and re.search(pattern, line)]
    assert len(starts) == 1, f"expected one location matching {pattern!r}, found {len(starts)}"
    indent = len(lines[starts[0]]) - len(lines[starts[0]].lstrip())
    body = []
    for line in lines[starts[0] + 1:]:
        if line.strip() == "}" and len(line) - len(line.lstrip()) == indent:
            break
        body.append(line)
    return "\n".join(body)


def test_handled_events_match_the_runtime():
    found = HANDLED_EVENTS.findall(PAGE)
    assert len(found) == 1, f"expected one `const HANDLED_EVENTS = [...]` line, found {len(found)}"
    assert json.loads(found[0]) == list(EVENT_TYPES)


@pytest.mark.parametrize("token", ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                                   "new Function"])
def test_page_never_builds_markup_from_strings(token):
    assert token not in PAGE


def test_page_hard_codes_no_cost_model_or_host():
    assert not re.search(r"\$\s*\d", PAGE)
    assert not model_id_pattern().search(PAGE)
    assert not re.search(r"https?://", PAGE)


def test_page_sends_no_overrides_and_reseeds_from_one_place():
    assert "overrides" not in PAGE and "run_id" not in PAGE
    assert PAGE.count("/internal/reseed") == 1


def test_proxy_reaches_internal_only_by_exact_match():
    headers = re.findall(r"^\s*location\s+(.*?)\s*\{", NGINX, re.M)
    internal = [h for h in headers if "/internal" in h]
    assert internal, "expected the exact /internal locations the page uses"
    assert all(h.startswith("= ") for h in internal), internal


def test_only_the_two_backend_routes_reach_the_backend():
    to_backend = [h for h in re.findall(r"^\s*location\s+(.*?)\s*\{", NGINX, re.M)
                  if "proxy_pass $backend" in location_block(r"location\s+" + re.escape(h) + r"\s*\{")]
    assert sorted(to_backend) == ["= /internal/planted", "= /internal/reseed"]
    assert NGINX.count("proxy_pass $backend") == 2


def test_message_route_streams_unbuffered():
    block = location_block(r"/messages\$")
    assert re.search(r"^\s*proxy_buffering off;", block, re.M)
    timeout = re.search(r"^\s*proxy_read_timeout (\d+)s;", block, re.M)
    assert timeout and int(timeout.group(1)) >= 300
