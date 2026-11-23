"""Role-separated multi-agent pipeline for threads-agent.

Roles:
  - visual_agent:      Portfolio & visual rendering ($0 tokens, pure Pillow)
  - copy_agent:        Post text & carousel caption writing + revision loop
  - editor_agent:      Independent Kazakh editorial & rule auditor (PASS / REJECT)
  - admin_gatekeeper:  Chief Admin in `auto` mode — final check, audit log, publish gateway
"""
from . import visual_agent, copy_agent, editor_agent, admin_gatekeeper

__all__ = ["visual_agent", "copy_agent", "editor_agent", "admin_gatekeeper"]
