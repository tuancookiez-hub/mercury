import sys
sys.path.insert(0, "/sandbox/shopper/scripts")
from buyer_agent_bridge import LLM_BASE_URL, LLM_MODEL, LLM_API_KEY
print(f"base={LLM_BASE_URL}")
print(f"model={LLM_MODEL}")
print(f"key_len={len(LLM_API_KEY)}")
