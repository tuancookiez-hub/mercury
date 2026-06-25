import sys, json
sys.path.insert(0, '/sandbox/project/src')
try:
    from hermes_skills.shopper.scripts.buyer_agent_bridge import run_agent
    print('import ok')
except Exception as e:
    print(f'import error: {e}')
    sys.exit(1)
result = run_agent('hello, who are you?', conversation_history=None)
print(json.dumps(result, default=str)[:300])
