
import sys, json, os
sys.path.insert(0, "/sandbox/shopper/scripts")
import buyer_agent_bridge

# Write debug info to a file
with open("/tmp/test_llm_debug.txt", "w") as f:
    f.write(f"base={buyer_agent_bridge.LLM_BASE_URL}\n")
    f.write(f"model={buyer_agent_bridge.LLM_MODEL}\n")
    f.write(f"key_len={len(buyer_agent_bridge.LLM_API_KEY)}\n")

try:
    result = buyer_agent_bridge._llm_chat(
        [{"role": "user", "content": "say hi in 3 words"}],
        max_tokens=2000
    )
    with open("/tmp/test_llm_debug.txt", "a") as f:
        f.write(f"result={json.dumps(result, default=str)[:1000]}\n")
except Exception as e:
    with open("/tmp/test_llm_debug.txt", "a") as f:
        f.write(f"error={type(e).__name__}: {e}\n")
