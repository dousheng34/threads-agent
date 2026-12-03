"""Role-separated multi-agent pipeline for threads-agent (8-agent studio).

Roles:
  - visual_agent:        Portfolio & visual rendering ($0 tokens, pure Pillow)
  - copy_agent:          Post text & carousel caption writing + revision loop
  - editor_agent:        Independent Kazakh editorial & rule auditor (PASS / REJECT)
  - admin_gatekeeper:    Chief Admin in `auto` mode — final check, audit log, publish gateway
  - competitor_analyst:  Competitor profile style analysis & own A/B hook ranking ($0 Python)
  - trend_scout:         Threads recommendations & keyword trend radar
  - lead_manager:        Hot buying-intent comment detector & CRM alert agent
  (+ comment_manager.py for live 60s replies & outreach)
"""
from . import (
    visual_agent,
    copy_agent,
    editor_agent,
    admin_gatekeeper,
    competitor_analyst,
    trend_scout,
    lead_manager,
    muse,
    knowledge_hub,
    critic_agent,
)

__all__ = [
    "visual_agent",
    "copy_agent",
    "editor_agent",
    "admin_gatekeeper",
    "competitor_analyst",
    "trend_scout",
    "lead_manager",
    "muse",
    "knowledge_hub",
    "critic_agent",
]
