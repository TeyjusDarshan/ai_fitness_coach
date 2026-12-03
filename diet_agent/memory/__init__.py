"""Conversation memory for the diet agent: every WhatsApp message both ways,
English copies for search, the per-turn context block, compaction into a
rolling summary, and checked client facts. See diet_agent/contracts.py
(MemoryStore)."""
from diet_agent.memory.store import SupabaseMemoryStore

__all__ = ["SupabaseMemoryStore"]
