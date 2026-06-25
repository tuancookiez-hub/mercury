
import sys, json, traceback
sys.path.insert(0, "/sandbox/shopper/scripts")
import buyer_agent_bridge

with open("/tmp/test_llm_debug.txt", "w") as f:
    f.write(f"base={buyer_agent_bridge.LLM_BASE_URL}\n")
    f.write(f"model={buyer_agent_bridge.LLM_MODEL}\n")
    f.write(f"key_len={len(buyer_agent_bridge.LLM_API_KEY)}\n")
    f.write("---STARTING LLM CALL---\n")
    f.flush()

try:
    result = buyer_agent_bridge._llm_chat(
        [{"role": "user", "content": "say hi"}],
        max_tokens=500
    )
    with open("/tmp/test_llm_debug.txt", "a") as f:
        f.write(f"---DONE---\n")
        f.write(f"result keys: {list(result.keys()) if isinstance(result, dict) else type(result)}\n")
        f.write(f"result: {json.dumps(result, default=str)[:1000]}\n")
except Exception as e:
    with open("/tmp/test_llm_debug.txt", "a") as f:
        f.write(f"---EXCEPTION---\n")
        f.write(f"error={type(e).__name__}: {e}\n")
        f.write(traceback.format_exc()[:500])
