
import sys, json
sys.path.insert(0, "/sandbox/shopper/scripts")
import buyer_agent_bridge
print(f"base={buyer_agent_bridge.LLM_BASE_URL}", file=sys.stderr)
print(f"model={buyer_agent_bridge.LLM_MODEL}", file=sys.stderr)
print(f"key_len={len(buyer_agent_bridge.LLM_API_KEY)}", file=sys.stderr)
result = buyer_agent_bridge._llm_chat(
    [{"role": "user", "content": "say hi in 3 words"}],
    max_tokens=2000
)
print(f"result={json.dumps(result, default=str)[:500]}", file=sys.stderr)
sys.stderr.flush()
